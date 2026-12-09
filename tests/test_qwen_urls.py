from ai_video.media.qwen_urls import qwen_service_root, wanx_size_parameter


def test_qwen_service_root_strips_compatible_mode():
    base = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    assert qwen_service_root(base) == (
        "https://token-plan.cn-beijing.maas.aliyuncs.com"
    )


def test_wanx_size_1_5k_16_9():
    assert wanx_size_parameter("1.5K", "16:9") == "1920*1080"
