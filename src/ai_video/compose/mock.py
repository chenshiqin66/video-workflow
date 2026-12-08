"""确定性的本地合成器。写入占位 mp4 字节。"""

from pathlib import Path


class MockComposer:
    """不调用 FFmpeg，只把占位内容写到 output_path。"""

    def compose(self, *, shots: list[dict], output_path: Path) -> None:
        del shots
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"mock-composition\n")
