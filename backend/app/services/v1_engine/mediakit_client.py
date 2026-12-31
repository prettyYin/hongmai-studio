"""火山引擎 AI MediaKit 云端无痕去字幕客户端。

依据 volcengine/mediakit-cli 公开协议实现：
1. POST /api/v1/tools-sync/request-media-upload-url -> 获取 file_id 与预签名上传地址
2. HTTP PUT 上传本地 MP4 -> 返回 file_id
3. POST /api/v1/tools/erase-video-subtitle-pro -> 提交异步去字幕任务（默认保护底部 10% 合规备案区）
4. GET  /api/v1/tasks/{task_id} -> 轮询终态并下载无痕去字幕临时视频

安全约定：绝不打印或返回明文 API Key。
"""
from __future__ import annotations

import logging
import mimetypes
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx

from app.services.v1_engine.ai_config import MediaKitConfig, get_mediakit_config

logger = logging.getLogger(__name__)

# Limit concurrent large PUT uploads to avoid saturating Windows uplink and triggering Errno 10053
_UPLOAD_SEM = threading.Semaphore(2)
_UPLOAD_CHUNK_BYTES = 262_144


def _iter_fh_chunks(fh: Any, chunk_size: int = _UPLOAD_CHUNK_BYTES) -> Iterator[bytes]:
    while True:
        chunk = fh.read(chunk_size)
        if not chunk:
            break
        yield chunk

# Protect bottom 10% compliance/filing disclaimer strip (备案|网备|妆特字|仅供参考|效果因人|AI生成)
DEFAULT_COMPLIANCE_SAFE_BOX: list[dict[str, float]] = [
    {"top_left_x": 0.0, "top_left_y": 0.0, "bottom_right_x": 1.0, "bottom_right_y": 0.90},
]

_DONE_STATUSES = {"completed", "succeeded", "success", "done", "finished", "ready"}
_FAIL_STATUSES = {"failed", "error", "canceled", "cancelled", "timeout", "terminated"}


class MediaKitError(RuntimeError):
    """Raised when Volcengine AI MediaKit returns an error or times out."""


def _unwrap_payload(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    return data


def _extract_task_status(payload: dict[str, Any]) -> str:
    for container in (payload, payload.get("result"), payload.get("data")):
        if not isinstance(container, dict):
            continue
        for key in ("status", "task_status", "state"):
            val = container.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip().lower()
    return ""


def _extract_video_url(payload: dict[str, Any]) -> str:
    for container in (payload.get("result"), payload.get("data"), payload):
        if not isinstance(container, dict):
            continue
        val = container.get("video_url") or container.get("output_url")
        if isinstance(val, str) and val.strip():
            return val.strip()
        output = container.get("output")
        if isinstance(output, dict):
            nested = output.get("video_url") or output.get("url")
            if isinstance(nested, str) and nested.strip():
                return nested.strip()
    return ""


def _extract_error_message(payload: dict[str, Any]) -> str:
    for key in ("error", "err", "message", "msg"):
        val = payload.get(key)
        if isinstance(val, dict):
            msg = val.get("message") or val.get("msg") or val.get("code")
            if msg:
                return str(msg)[:300]
        elif isinstance(val, str) and val.strip():
            return val.strip()[:300]
    for sub in ("result", "data"):
        container = payload.get(sub)
        if isinstance(container, dict):
            msg = container.get("error") or container.get("message") or container.get("reason")
            if msg:
                return str(msg)[:300]
    return "未知云端错误"


class MediaKitClient:
    def __init__(self, config: MediaKitConfig | None = None, *, session: httpx.Client | None = None) -> None:
        self.config = config or get_mediakit_config()
        if not self.config.api_key:
            raise MediaKitError("未配置火山 AI MediaKit 密钥（请检查 ai_mediakit.txt 或环境变量 MEDIAKIT_API_KEY）")
        self.endpoint = self.config.endpoint.rstrip("/")
        self._custom_session = session is not None
        self.session = session or httpx.Client(trust_env=False, follow_redirects=True, timeout=120.0)
        self._orig_session_request = self.session.request
        self._orig_session_stream = getattr(self.session, "stream", None)

    def _use_custom_request(self) -> bool:
        return self._custom_session or (self.session.request != self._orig_session_request)

    def _use_custom_stream(self) -> bool:
        return self._custom_session or (getattr(self.session, "stream", None) != self._orig_session_stream)

    def _headers(self, *, json_body: bool = True, close_connection: bool = False) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Accept": "application/json",
            "X-Amk-Task-Source": "cli",
            "X-Amk-Cli-Runtime": "antigravity",
            "X-Amk-Cli-Version": "1.0.0",
        }
        if json_body:
            headers["Content-Type"] = "application/json"
        if close_connection:
            headers["Connection"] = "close"
        return headers

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_payload: dict[str, Any] | None = None,
        timeout: int = 60,
        max_attempts: int = 4,
    ) -> tuple[int, dict[str, Any]]:
        url = f"{self.endpoint}/{path.lstrip('/')}"
        use_custom = self._use_custom_request()
        headers = self._headers(json_body=json_payload is not None, close_connection=not use_custom)
        last_err_msg = ""
        for attempt in range(1, max(1, max_attempts) + 1):
            try:
                if use_custom:
                    resp = self.session.request(
                        method,
                        url,
                        headers=headers,
                        json=json_payload,
                        timeout=timeout,
                    )
                else:
                    req_timeout = httpx.Timeout(connect=30.0, read=float(timeout), write=float(timeout), pool=30.0)
                    with httpx.Client(
                        trust_env=False,
                        follow_redirects=True,
                        http2=False,
                        timeout=req_timeout,
                    ) as client:
                        resp = client.request(
                            method,
                            url,
                            headers=headers,
                            json=json_payload,
                        )
                try:
                    body = resp.json() if resp.content else {}
                except ValueError:
                    body = {"message": resp.text[:300]}
                return resp.status_code, _unwrap_payload(body)
            except (httpx.TransportError, httpx.TimeoutException, OSError) as exc:
                last_err_msg = f"{type(exc).__name__}: {exc}"
                if attempt >= max_attempts:
                    break
                delay = min(12.0, 1.0 * (2 ** (attempt - 1)))
                logger.warning(
                    "AI MediaKit 接口 %s %s 第 %d/%d 次发生网络异常（%s），%.1fs 后重试",
                    method, path, attempt, max_attempts, last_err_msg, delay,
                )
                time.sleep(delay)
        raise MediaKitError(f"请求 AI MediaKit 接口网络异常（{method} {path}）：{last_err_msg}")

    def test_connection(self) -> dict[str, Any]:
        """Verify auth via non-destructive task lookup (404=auth OK, 401/403=bad key)."""
        t0 = time.monotonic()
        status_code, payload = self._request_json(
            "GET", "/api/v1/tasks/00000000-0000-0000-0000-000000000000", timeout=20,
        )
        elapsed_ms = round((time.monotonic() - t0) * 1000)
        if status_code in (401, 403):
            raise MediaKitError(f"AI MediaKit 鉴权失败（HTTP {status_code}）：{_extract_error_message(payload)}")
        if status_code == 404 or (200 <= status_code < 300):
            return {
                "ok": True,
                "endpoint": self.endpoint,
                "elapsed_ms": elapsed_ms,
                "http_status": status_code,
            }
        # Some gateways return 400 for invalid UUID format while still authenticating the key
        msg = _extract_error_message(payload)
        if status_code == 400 and "key" not in msg.lower() and "auth" not in msg.lower():
            return {
                "ok": True,
                "endpoint": self.endpoint,
                "elapsed_ms": elapsed_ms,
                "http_status": status_code,
            }
        raise MediaKitError(f"AI MediaKit 连通性异常（HTTP {status_code}）：{msg}")

    def request_upload_target(self, tool_name: str = "erase-video-subtitle-pro") -> dict[str, Any]:
        status_code, payload = self._request_json(
            "POST",
            "/api/v1/tools-sync/request-media-upload-url",
            json_payload={"tool_name": tool_name},
            timeout=60,
        )
        if status_code >= 400 or payload.get("success") is False:
            raise MediaKitError(
                f"申请 AI MediaKit 上传地址失败（HTTP {status_code}）：{_extract_error_message(payload)}"
            )
        result = payload.get("result")
        if not isinstance(result, dict):
            raise MediaKitError("申请 AI MediaKit 上传地址响应缺少 result 字段")
        file_id = str(result.get("file_id") or "").strip()
        upload_url = str(result.get("upload_url") or "").strip()
        method = str(result.get("method") or "PUT").strip().upper()
        if not file_id or not upload_url:
            raise MediaKitError("申请 AI MediaKit 上传地址返回缺少 file_id 或 upload_url")
        headers: dict[str, str] = {}
        raw_headers = result.get("upload_headers")
        if isinstance(raw_headers, list):
            for item in raw_headers:
                if isinstance(item, dict):
                    k = str(item.get("key") or item.get("name") or item.get("header") or "").strip()
                    v = str(item.get("value") or item.get("val") or "").strip()
                    if k:
                        headers[k] = v
                elif isinstance(item, str) and ":" in item:
                    k, v = item.split(":", 1)
                    headers[k.strip()] = v.strip()
        elif isinstance(raw_headers, dict):
            headers = {str(k).strip(): str(v).strip() for k, v in raw_headers.items() if str(k).strip()}
        return {
            "file_id": file_id,
            "upload_url": upload_url,
            "method": method,
            "headers": headers,
        }

    def upload_local_video(
        self,
        local_path: Path,
        tool_name: str = "erase-video-subtitle-pro",
        *,
        max_attempts: int = 5,
    ) -> str:
        file_size = local_path.stat().st_size
        last_err_msg = ""
        for attempt in range(1, max(1, max_attempts) + 1):
            try:
                with _UPLOAD_SEM:
                    target = self.request_upload_target(tool_name=tool_name)
                    headers = dict(target["headers"])
                    lower_keys = {k.lower() for k in headers}
                    if "content-type" not in lower_keys:
                        guessed, _ = mimetypes.guess_type(str(local_path))
                        headers["Content-Type"] = guessed or "video/mp4"
                    if "content-length" not in lower_keys:
                        headers["Content-Length"] = str(file_size)
                    if "connection" not in lower_keys:
                        headers["Connection"] = "close"

                    use_session = self._use_custom_request()
                    with local_path.open("rb") as fh:
                        if use_session:
                            resp = self.session.request(
                                target["method"],
                                target["upload_url"],
                                content=fh,
                                headers=headers,
                                timeout=600.0,
                            )
                        else:
                            # Fresh short-lived HTTP/1.1 client per attempt so broken sockets are never reused
                            upload_timeout = httpx.Timeout(connect=30.0, read=180.0, write=180.0, pool=30.0)
                            with httpx.Client(
                                trust_env=False,
                                follow_redirects=True,
                                http2=False,
                                timeout=upload_timeout,
                            ) as upload_client:
                                resp = upload_client.request(
                                    target["method"],
                                    target["upload_url"],
                                    content=_iter_fh_chunks(fh),
                                    headers=headers,
                                )
                if resp.status_code >= 500:
                    raise MediaKitError(
                        f"上传视频至 AI MediaKit 服务端异常（HTTP {resp.status_code}）：{resp.text[:300]}"
                    )
                if resp.status_code >= 400:
                    raise MediaKitError(
                        f"上传视频至 AI MediaKit 失败（HTTP {resp.status_code}）：{resp.text[:300]}"
                    )
                return str(target["file_id"])
            except (httpx.TransportError, httpx.TimeoutException, OSError) as exc:
                last_err_msg = f"{type(exc).__name__}: {exc}"
                if attempt >= max_attempts:
                    break
                delay = min(20.0, 2.0 * (2 ** (attempt - 1)))
                logger.warning(
                    "AI MediaKit 上传第 %d/%d 次发生网络异常（%s），%.1fs 后重试",
                    attempt, max_attempts, last_err_msg, delay,
                )
                time.sleep(delay)
            except MediaKitError as exc:
                err_text = str(exc)
                is_retryable = ("服务端异常" in err_text) or ("网络异常" in err_text)
                if not is_retryable or attempt >= max_attempts:
                    raise
                last_err_msg = err_text
                delay = min(20.0, 2.0 * (2 ** (attempt - 1)))
                logger.warning(
                    "AI MediaKit 上传第 %d/%d 次发生可重试异常（%s），%.1fs 后重试",
                    attempt, max_attempts, last_err_msg, delay,
                )
                time.sleep(delay)
        raise MediaKitError(f"上传视频至 AI MediaKit 多次重试仍失败：{last_err_msg}")

    def submit_erase_subtitle(
        self,
        file_id: str,
        *,
        mode: str = "Subtitle",
        model_version: str = "v5",
        output_encode_mode: str = "Quality",
        erase_ratio_location: list[dict[str, float]] | None = None,
        tool_name: str = "erase-video-subtitle-pro",
    ) -> str:
        body: dict[str, Any] = {
            "video_url": file_id,
            "mode": mode,
        }
        if tool_name == "erase-video-subtitle-pro":
            body["model_version"] = model_version
            body["output_encode_mode"] = output_encode_mode
        if erase_ratio_location is not None:
            body["erase_ratio_location"] = erase_ratio_location

        status_code, payload = self._request_json(
            "POST",
            f"/api/v1/tools/{tool_name}",
            json_payload=body,
            timeout=120,
        )
        if status_code >= 400 or payload.get("success") is False:
            raise MediaKitError(
                f"提交去字幕任务失败（{tool_name}, HTTP {status_code}）：{_extract_error_message(payload)}"
            )
        task_id = ""
        for container in (payload, payload.get("result"), payload.get("data")):
            if isinstance(container, dict) and container.get("task_id"):
                task_id = str(container["task_id"]).strip()
                break
        if not task_id:
            raise MediaKitError(f"提交去字幕任务响应缺少 task_id（{tool_name}）")
        return task_id

    def poll_task(
        self,
        task_id: str,
        *,
        poll_interval: float = 5.0,
        timeout_sec: float = 900.0,
        require_video_url: bool = True,
        on_poll: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_sec
        logged_keys = False
        while True:
            status_code, payload = self._request_json("GET", f"/api/v1/tasks/{task_id}", timeout=60)
            if not logged_keys:
                res_obj = payload.get("result")
                logger.info(
                    "MediaKit poll schema task=%s http=%s top_keys=%s result_keys=%s",
                    task_id,
                    status_code,
                    sorted(payload.keys()),
                    sorted(res_obj.keys()) if isinstance(res_obj, dict) else type(res_obj).__name__,
                )
                logged_keys = True
            if status_code >= 400:
                raise MediaKitError(
                    f"查询任务失败（task={task_id}, HTTP {status_code}）：{_extract_error_message(payload)}"
                )
            if payload.get("success") is False:
                raise MediaKitError(
                    f"任务返回失败（task={task_id}）：{_extract_error_message(payload)}"
                )
            status = _extract_task_status(payload)
            if on_poll:
                on_poll(status)
            if status in _DONE_STATUSES:
                if require_video_url:
                    video_url = _extract_video_url(payload)
                    if not video_url:
                        raise MediaKitError(f"去字幕任务已完成但缺少输出 video_url（task={task_id}）")
                    return {"task_id": task_id, "status": status, "video_url": video_url, "raw": payload}
                result_obj = payload.get("result") or payload.get("data") or {}
                if not isinstance(result_obj, dict):
                    result_obj = {}
                return {"task_id": task_id, "status": status, "result": result_obj, "raw": payload}
            if status in _FAIL_STATUSES:
                raise MediaKitError(
                    f"云端任务失败（task={task_id}, status={status}）：{_extract_error_message(payload)}"
                )
            if time.monotonic() >= deadline:
                raise MediaKitError(f"云端任务超时（task={task_id}, last_status={status or 'unknown'}）")
            time.sleep(poll_interval)

    def transcribe_local_audio(
        self,
        audio_path: Path,
        *,
        language: str = "cmn-Hans-CN",
        content_type: str = "speech",
        enable_speaker_info: bool = True,
        enable_confidence: bool = True,
        poll_interval: float = 3.0,
        timeout_sec: float = 300.0,
        on_heartbeat: Callable[[str], None] | None = None,
    ) -> list[dict[str, Any]]:
        """Upload local audio and run Volcengine AI MediaKit `asr-subtitles` with speaker diarization."""
        if on_heartbeat:
            on_heartbeat("asr_uploading")
        file_id = self.upload_local_video(audio_path, tool_name="asr-subtitles")
        body: dict[str, Any] = {
            "audio_url": file_id,
            "enable_speaker_info": bool(enable_speaker_info),
            "enable_confidence": bool(enable_confidence),
        }
        if language:
            body["language"] = language
        if content_type:
            body["content_type"] = content_type
        status_code, payload = self._request_json(
            "POST", "/api/v1/tools/asr-subtitles", json_payload=body, timeout=120,
        )
        if status_code >= 400 or payload.get("success") is False:
            raise MediaKitError(
                f"提交 ASR 语音识别任务失败（HTTP {status_code}）：{_extract_error_message(payload)}"
            )
        task_id = ""
        for container in (payload, payload.get("result"), payload.get("data")):
            if isinstance(container, dict) and container.get("task_id"):
                task_id = str(container["task_id"]).strip()
                break
        if not task_id:
            raise MediaKitError("提交 ASR 任务响应缺少 task_id")

        res = self.poll_task(
            task_id,
            poll_interval=poll_interval,
            timeout_sec=timeout_sec,
            require_video_url=False,
            on_poll=on_heartbeat,
        )
        result_obj = res.get("result") or {}
        raw_obj = res.get("raw") or {}
        logger.info(
            "MediaKit ASR completed task=%s result_keys=%s raw_keys=%s",
            task_id,
            sorted(result_obj.keys()) if isinstance(result_obj, dict) else type(result_obj).__name__,
            sorted(raw_obj.keys()) if isinstance(raw_obj, dict) else type(raw_obj).__name__,
        )
        raw_subs = result_obj.get("subtitles") or raw_obj.get("subtitles") or []
        if not isinstance(raw_subs, list):
            return []
        cues: list[dict[str, Any]] = []
        for item in raw_subs:
            if not isinstance(item, dict):
                continue
            text = str(item.get("subtitle_text") or item.get("text") or "").strip()
            if not text:
                continue
            try:
                st = float(item.get("start_time", item.get("start_sec", 0.0)) or 0.0)
                et = float(item.get("end_time", item.get("end_sec", st)) or st)
            except (TypeError, ValueError):
                continue
            # Defensive ms->sec normalization if provider returns milliseconds
            if et > 10000:
                st /= 1000.0
                et /= 1000.0
            speaker = str(item.get("speaker") or item.get("speaker_id") or "").strip()
            conf_raw = item.get("confidence")
            conf = float(conf_raw) if isinstance(conf_raw, (int, float)) else 0.0
            cue_entry: dict[str, Any] = {
                "start_sec": round(max(0.0, st), 2),
                "end_sec": round(max(st, et), 2),
                "text": text,
                "speaker": speaker,
                "confidence": round(max(0.0, min(1.0, conf)), 3),
            }
            raw_words = item.get("words") or item.get("word_list") or item.get("utterance_words")
            if isinstance(raw_words, list) and raw_words:
                parsed_words: list[dict[str, Any]] = []
                for w in raw_words:
                    if not isinstance(w, dict):
                        continue
                    wt = str(w.get("text") or w.get("word") or "").strip()
                    if not wt:
                        continue
                    try:
                        ws = float(w.get("start_time", w.get("start_sec", w.get("start", st))) or st)
                        we = float(w.get("end_time", w.get("end_sec", w.get("end", ws))) or ws)
                    except (TypeError, ValueError):
                        continue
                    if we > 10000:
                        ws /= 1000.0
                        we /= 1000.0
                    parsed_words.append({"t": wt, "s": round(max(0.0, ws), 3), "e": round(max(ws, we), 3)})
                if parsed_words:
                    cue_entry["words"] = parsed_words
            cues.append(cue_entry)
        cues.sort(key=lambda c: (c["start_sec"], c["end_sec"]))
        return cues

    def download_result(self, video_url: str, dest_path: Path, *, max_attempts: int = 4) -> Path:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        use_custom = self._use_custom_stream()
        last_err_msg = ""
        for attempt in range(max(1, max_attempts)):
            try:
                if use_custom:
                    with self.session.stream("GET", video_url, timeout=600.0) as resp:
                        if resp.status_code >= 400:
                            raise MediaKitError(f"下载去字幕成品失败（HTTP {resp.status_code}）")
                        with dest_path.open("wb") as out:
                            for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                                if chunk:
                                    out.write(chunk)
                else:
                    dl_timeout = httpx.Timeout(connect=30.0, read=300.0, write=60.0, pool=30.0)
                    with httpx.Client(
                        trust_env=False,
                        follow_redirects=True,
                        http2=False,
                        timeout=dl_timeout,
                    ) as client:
                        with client.stream("GET", video_url, headers={"Connection": "close"}) as resp:
                            if resp.status_code >= 400:
                                raise MediaKitError(f"下载去字幕成品失败（HTTP {resp.status_code}）")
                            with dest_path.open("wb") as out:
                                for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                                    if chunk:
                                        out.write(chunk)
                if dest_path.is_file() and dest_path.stat().st_size > 0:
                    return dest_path
                raise MediaKitError("下载的去字幕文件为空")
            except (httpx.TransportError, httpx.TimeoutException, OSError, MediaKitError) as exc:
                last_err_msg = str(exc) if isinstance(exc, MediaKitError) else f"{type(exc).__name__}: {exc}"
                if attempt < max_attempts - 1:
                    delay = 2.0 * (attempt + 1)
                    logger.warning(
                        "AI MediaKit 下载第 %d/%d 次失败（%s），%.1fs 后重试",
                        attempt + 1, max_attempts, last_err_msg, delay,
                    )
                    time.sleep(delay)
        raise MediaKitError(f"下载去字幕成品失败：{last_err_msg}")

    def erase_local_video(
        self,
        input_mp4: Path,
        output_mp4: Path,
        *,
        mode: str = "Subtitle",
        model_version: str = "v5",
        output_encode_mode: str = "Quality",
        erase_ratio_location: list[dict[str, float]] | None = None,
        tool_name: str = "erase-video-subtitle-pro",
        poll_interval: float = 5.0,
        timeout_sec: float = 900.0,
        on_heartbeat: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Full 4-step local-to-local cloud subtitle erasure."""
        safe_box = DEFAULT_COMPLIANCE_SAFE_BOX if erase_ratio_location is None else erase_ratio_location
        if on_heartbeat:
            on_heartbeat("uploading")
        file_id = self.upload_local_video(input_mp4, tool_name=tool_name)
        if on_heartbeat:
            on_heartbeat("submitted")
        task_id = self.submit_erase_subtitle(
            file_id,
            mode=mode,
            model_version=model_version,
            output_encode_mode=output_encode_mode,
            erase_ratio_location=safe_box,
            tool_name=tool_name,
        )
        res = self.poll_task(
            task_id,
            poll_interval=poll_interval,
            timeout_sec=timeout_sec,
            on_poll=on_heartbeat,
        )
        if on_heartbeat:
            on_heartbeat("downloading")
        self.download_result(res["video_url"], output_mp4)
        return {
            "task_id": task_id,
            "tool_name": tool_name,
            "engine": f"mediakit-erase-pro-{model_version}" if tool_name.endswith("-pro") else "mediakit-erase",
            "output_path": str(output_mp4),
        }
