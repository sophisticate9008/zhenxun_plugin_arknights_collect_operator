import io

from zhenxun.utils.http_utils import AsyncHttpx

PRTS_REQUEST_HEADERS = {"User-Agent": "zhenxun-plugin-arknights-collect-operator/0.4"}


async def fetch_html_text(url: str) -> str | None:
    """异步获取网页内容"""
    r = await AsyncHttpx.get(url=url, headers=PRTS_REQUEST_HEADERS)
    return r.text if r.status_code == 200 else None


async def fetch_json(url: str, params: dict | None = None) -> dict | None:
    """异步获取网页json"""
    r = await AsyncHttpx.get(
        url=url,
        params=params,
        headers=PRTS_REQUEST_HEADERS,
    )
    if r.status_code == 200:
        try:
            return r.json()
        except ValueError:  # 捕获 JSON 解码错误
            return None
    return None


async def fetch_media(url: str) -> io.BytesIO | None:
    """异步获取媒体文件字节流"""
    r = await AsyncHttpx.get(url=url, headers=PRTS_REQUEST_HEADERS)
    return io.BytesIO(r.content) if r.status_code == 200 else None
