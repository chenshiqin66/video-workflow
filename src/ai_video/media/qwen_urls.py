"""千问服务根地址与万相尺寸参数。不依赖其他视频项目。"""

_STRIP_SUFFIXES = (
    "/compatible-mode/v1",
    "/compatible-mode",
    "/api/v1",
)

# 先用 x 分隔，再换成协议要求的星号。未知组合回退 1.5K 16:9。
_WANX_PIXELS = {
    ("1.5K", "16:9"): "1920x1080",
}
_FALLBACK_PIXELS = "1920x1080"


def qwen_service_root(base_url: str) -> str:
    root = base_url.strip().rstrip("/")
    changed = True
    while changed:
        changed = False
        for suffix in _STRIP_SUFFIXES:
            if root.endswith(suffix):
                root = root[: -len(suffix)].rstrip("/")
                changed = True
                break
    return root


def wanx_size_parameter(size: str, ratio: str) -> str:
    pixels = _WANX_PIXELS.get((size, ratio), _FALLBACK_PIXELS)
    return pixels.replace("x", "*")
