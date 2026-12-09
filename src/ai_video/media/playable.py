"""复制入库的可播短媒体，供 mock Provider 与 mock 成片使用。"""

from pathlib import Path
import shutil

_ASSETS = Path(__file__).resolve().parent / "playable_assets"


def _copy(name: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_ASSETS / name, dest)


def copy_playable_image(dest: Path) -> None:
    _copy("frame.png", dest)


def copy_playable_video(dest: Path) -> None:
    _copy("clip.mp4", dest)


def copy_playable_audio(dest: Path) -> None:
    _copy("voice.wav", dest)
