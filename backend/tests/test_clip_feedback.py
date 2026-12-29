"""Stored diagnostics remain useful to operators while editors see actionable copy."""
import pytest

from app.services.clip_feedback import display_error


@pytest.mark.parametrize(("stored", "shown"), [
    (None, None),
    ("", ""),
    ("视频上传已过期", "视频上传已过期"),
    ("第 56 镜原料区间 [4836,5301) 尚未覆盖完整", "第 56 镜素材不完整，请重新处理"),
    ("第 22～25 镜原片段缺失或音画校验失败", "第 22～25 镜视频缺失或音画异常，请重新处理"),
    ("第 3 镜 · 本地 ProPainter 去字幕失败，请检查模型或显存后重试",
     "第 3 镜 · 去字幕失败，请重试。若仍失败，请联系管理员。"),
    ("ProPainter 处理后帧数不符，预期 50 帧，实际 49 帧，已停止叠字",
     "去字幕后的视频帧数与原片不一致，请重新处理"),
    ("第 4 镜 · ProPainter 处理后仍有字幕，片段内帧号 15「这句还在」",
     "第 4 镜 · 去字幕后仍检测到「这句还在」，请重新处理"),
    ("ProPainter 处理后仍有字幕，片段内帧号 15「第 2 件」，已停止叠字",
     "去字幕后仍检测到「第 2 件」，请重新处理"),
    ("视频处理失败，请检查处理进程日志后重试", "视频处理失败，请重试。若仍失败，请联系管理员。"),
    ("入库失败，请检查帧索引、媒体文件和本机处理日志", "原料入库失败，请重试。若仍失败，请联系管理员。"),
])
def test_display_error(stored, shown):
    assert display_error(stored) == shown
    assert display_error(shown) == shown
