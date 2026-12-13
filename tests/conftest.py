"""测试环境隔离：默认不打真网、不扣费。

本机 .env 现在开着真 provider（IMAGE_PROVIDER=qwen、VIDEO_PROVIDER=ppio、
AUDIO_PROVIDER=qwen），若测试直接读 .env，happy-path 会真去调付费接口并卡在轮询。
这里用进程环境变量把媒体/音频/合成钉回 stub/mock——pydantic-settings 里 env 源
优先于 .env。用户想跑真链路时自己在 shell 里 export，setdefault 不会覆盖。

内容链（research / text）仍读本机 .env，相关测试自行 patch，不改回假数据。
VIDEO_TRIGGER 固定 auto：内容审通过后自动跑到镜头审（旧行为），
手动闸门由专门用例覆盖。
"""

import os

os.environ.setdefault("MEDIA_MODE", "mock")
os.environ.setdefault("IMAGE_PROVIDER", "stub")
os.environ.setdefault("VIDEO_PROVIDER", "stub")
os.environ.setdefault("AUDIO_MODE", "mock")
os.environ.setdefault("AUDIO_PROVIDER", "stub")
os.environ.setdefault("COMPOSE_MODE", "mock")
os.environ.setdefault("VIDEO_TRIGGER", "auto")
