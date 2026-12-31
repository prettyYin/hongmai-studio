"""Present stored job diagnostics without changing the original failure records."""
import re


_MESSAGES = {
    "视频处理失败，请检查处理进程日志后重试": "视频处理失败，请重试。若仍失败，请联系管理员。",
    "入库失败，请检查帧索引、媒体文件和本机处理日志": "原料入库失败，请重试。若仍失败，请联系管理员。",
    "本地 ProPainter 去字幕失败，请检查模型或显存后重试": "去字幕失败，请重试。若仍失败，请联系管理员。",
}


def display_error(message: str | None) -> str | None:
    if not message:
        return message
    # Imports identify the shot before the same diagnostic used by the renderer.
    prefix = re.match(r"第 \d+ 镜 · ", message)
    label = prefix[0] if prefix else ""
    reason = message[len(label):]
    if reason in _MESSAGES:
        return label + _MESSAGES[reason]
    if reason.startswith("ProPainter 处理后帧数不符"):
        return label + "去字幕后的视频帧数与原片不一致，请重新处理"
    if residual := re.fullmatch(r"ProPainter 处理后仍有字幕，片段内帧号 \d+「(.*)」(?:，已停止叠字)?", reason):
        return label + f"去字幕后仍检测到「{residual[1]}」，请重新处理"
    if gap := re.fullmatch(r"(第 \d+ 镜)原料区间 \[\d+,\d+\) 尚未覆盖完整", message):
        return gap[1] + "素材不完整，请重新处理"
    if missing := re.fullmatch(r"(第 \d+～\d+ 镜)原片段缺失或音画校验失败", message):
        return missing[1] + "视频缺失或音画异常，请重新处理"
    return message
