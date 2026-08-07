"""天气与网页正文的在线内容适配器。"""
from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser
import ipaddress
import json
import re
import socket
import ssl
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

try:
    import certifi
except ImportError:
    certifi = None
try:
    import truststore
except ImportError:
    truststore = None

USER_AGENT = "OneReader/1.0 (personal text reader)"
MAX_RESPONSE_BYTES = 6 * 1024 * 1024


@dataclass
class OnlineDocument:
    title: str
    source: str
    text: str


class ArticleParser(HTMLParser):
    """将 HTML 转成适合单行阅读的标题、段落和列表文本。"""

    BLOCK_TAGS = {"article", "main", "p", "h1", "h2", "h3", "h4", "li", "blockquote", "br", "tr"}
    SKIP_TAGS = {"script", "style", "noscript", "svg", "canvas", "form", "nav", "footer", "aside"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self.skip_depth = 0
        self.in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in self.SKIP_TAGS:
            self.skip_depth += 1
        if tag == "title":
            self.in_title = True
        if not self.skip_depth and tag in self.BLOCK_TAGS:
            self.parts.append("\n")
            if tag == "li":
                self.parts.append("• ")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self.in_title = False
        if tag in self.SKIP_TAGS and self.skip_depth:
            self.skip_depth -= 1
        if not self.skip_depth and tag in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        value = re.sub(r"\s+", " ", data).strip()
        if not value:
            return
        if self.in_title:
            self.title_parts.append(value)
        self.parts.append(value + " ")

    def result(self) -> tuple[str, str]:
        title = " ".join(self.title_parts).strip()
        lines = [re.sub(r"\s+", " ", line).strip() for line in "".join(self.parts).splitlines()]
        lines = [line for line in lines if len(line) > 1]
        return title, "　".join(lines)


def _public_http_url(url: str) -> str:
    if "://" not in url:
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("只支持有效的 HTTP 或 HTTPS 地址。")
    try:
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
        if any(ipaddress.ip_address(item[4][0]).is_private or ipaddress.ip_address(item[4][0]).is_loopback for item in addresses):
            raise ValueError("不允许访问本机或内网地址。")
    except socket.gaierror as error:
        raise ValueError("无法解析网页地址。") from error
    return url


def _download(url: str) -> tuple[bytes, str]:
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/json"})
    if truststore:
        context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    else:
        context = ssl.create_default_context(cafile=certifi.where()) if certifi else ssl.create_default_context()
    with urlopen(request, timeout=12, context=context) as response:
        content_type = response.headers.get_content_type()
        length = response.headers.get("Content-Length")
        if length and int(length) > MAX_RESPONSE_BYTES:
            raise ValueError("在线内容过大，无法载入。")
        data = response.read(MAX_RESPONSE_BYTES + 1)
        if len(data) > MAX_RESPONSE_BYTES:
            raise ValueError("在线内容超过 6 MB 限制。")
        charset = response.headers.get_content_charset() or "utf-8"
    return data, f"{content_type}; charset={charset}"


def fetch_article(url: str) -> OnlineDocument:
    url = _public_http_url(url.strip())
    data, metadata = _download(url)
    charset = metadata.rsplit("charset=", 1)[-1]
    try:
        html = data.decode(charset, errors="replace")
    except LookupError:
        html = data.decode("utf-8", errors="replace")
    parser = ArticleParser()
    parser.feed(html)
    title, text = parser.result()
    if len(text) < 30:
        raise ValueError("未能从该网页提取到足够的可读正文。")
    return OnlineDocument(title or urlparse(url).hostname or "网页", url, text)


WEATHER_CODES = {
    0: "晴", 1: "大致晴朗", 2: "局部多云", 3: "阴", 45: "雾", 48: "雾凇",
    51: "小毛毛雨", 53: "毛毛雨", 55: "强毛毛雨", 61: "小雨", 63: "中雨", 65: "大雨",
    71: "小雪", 73: "中雪", 75: "大雪", 80: "阵雨", 81: "较强阵雨", 82: "强阵雨",
    95: "雷雨", 96: "雷雨伴冰雹", 99: "强雷雨伴冰雹",
}


def _decode_weather_response(data: bytes, service_name: str) -> dict[str, object]:
    """解析天气服务响应，并为临时服务异常提供可读提示。"""
    try:
        payload = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{service_name}返回了无效数据，请稍后重试。") from error
    if not isinstance(payload, dict):
        raise ValueError(f"{service_name}返回了无法识别的数据，请稍后重试。")
    if payload.get("error"):
        reason = payload.get("reason")
        raise ValueError(f"{service_name}暂时无法提供服务{f'：{reason}' if reason else '。'}")
    return payload


def fetch_weather(city: str) -> OnlineDocument:
    city = city.strip()
    if not city:
        raise ValueError("请输入城市名称。")
    geo_url = "https://geocoding-api.open-meteo.com/v1/search?name=" + quote(city) + "&count=1&language=zh&format=json"
    geo_data, _ = _download(geo_url)
    result = _decode_weather_response(geo_data, "城市定位服务")
    places = result.get("results") or []
    if not places:
        raise ValueError("没有找到该城市。")
    place = places[0]
    if not isinstance(place, dict):
        raise ValueError("城市定位服务返回的数据不完整，请稍后重试。")
    latitude, longitude = place["latitude"], place["longitude"]
    weather_url = (
        "https://api.open-meteo.com/v1/forecast?"
        f"latitude={latitude}&longitude={longitude}"
        "&current=temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m"
        "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max&timezone=auto&forecast_days=3"
    )
    weather_data, _ = _download(weather_url)
    weather = _decode_weather_response(weather_data, "天气服务")
    try:
        current, daily = weather["current"], weather["daily"]
    except KeyError as error:
        raise ValueError("天气服务返回的数据不完整，请稍后重试。") from error
    if not isinstance(current, dict) or not isinstance(daily, dict):
        raise ValueError("天气服务返回的数据格式异常，请稍后重试。")
    location = " ".join(filter(None, [place.get("name"), place.get("admin1"), place.get("country")]))
    lines = [
        f"{location}｜{WEATHER_CODES.get(current['weather_code'], '未知天气')}｜{current['temperature_2m']}°C｜体感 {current['apparent_temperature']}°C",
        f"湿度 {current['relative_humidity_2m']}%｜风速 {current['wind_speed_10m']} km/h",
    ]
    for index, day in enumerate(daily["time"]):
        label = "今天" if index == 0 else ("明天" if index == 1 else day)
        lines.append(
            f"{label} {daily['temperature_2m_min'][index]}～{daily['temperature_2m_max'][index]}°C"
            f"｜最高降水概率 {daily['precipitation_probability_max'][index]}%"
        )
    return OnlineDocument(f"{location}天气", weather_url, "　".join(lines))
