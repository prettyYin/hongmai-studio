"""可插拔多模态大模型适配器（火山引擎方舟 / Google Gemini / OpenAI 兼容及未来本地服务器）。"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import threading
import time
from abc import ABC, abstractmethod
from typing import Any

import httpx

from app.services.v1_engine.ai_config import AIConfig, get_ai_config

logger = logging.getLogger(__name__)
LLM_CONCURRENCY_SEM = threading.Semaphore(max(1, int(os.getenv("CLIP_LLM_MAX_CONCURRENCY", "8"))))


class ModelAdapterError(RuntimeError):
    """Raised when the multimodal provider call fails or returns unparseable JSON."""


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Robustly extract a JSON object from model text, stripping markdown fences or reasoning traces."""
    text = (raw_text or "").strip()
    if not text:
        raise ModelAdapterError("模型返回了空内容")

    # 1. Direct parse
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # 2. Markdown code fence ```json ... ```
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        try:
            parsed = json.loads(fence.group(1))
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    # 3. Outermost { ... } slice
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidate = text[start : end + 1]
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError as exc:
            raise ModelAdapterError(f"无法解析模型返回的 JSON：{exc.msg}（位置 {exc.pos}）") from exc

    raise ModelAdapterError(f"模型输出中未找到有效 JSON 对象（长度 {len(text)}）")


def _tiny_test_jpeg() -> bytes:
    """128x128 solid coral JPEG for broad VLM compatibility."""
    import cv2
    import numpy as np

    img = np.full((128, 128, 3), (72, 29, 225), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
    if not ok:
        raise ModelAdapterError("生成测试图片失败")
    return bytes(buf)


class BaseMultimodalAdapter(ABC):
    def __init__(self, config: AIConfig):
        self.config = config

    @abstractmethod
    def complete_json(
        self,
        *,
        system_prompt: str,
        user_text: str,
        images: list[tuple[str, bytes]] | None = None,
        max_tokens: int = 8192,
        temperature: float = 0.1,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    def test_connection(self) -> dict[str, Any]:
        t0 = time.monotonic()
        result = self.complete_json(
            system_prompt="你是一个多模态连通性测试助手。请严格只返回一个 JSON 对象。",
            user_text='请观察这张 128x128 纯色测试图的主色调，并返回 JSON：{"ok": true, "color": "颜色中文名"}',
            images=[("image/jpeg", _tiny_test_jpeg())],
            max_tokens=256,
            temperature=0.0,
        )
        elapsed_ms = round((time.monotonic() - t0) * 1000)
        return {
            "ok": bool(result.get("ok", True)),
            "provider": self.config.provider,
            "model": self.config.model,
            "elapsed_ms": elapsed_ms,
            "sample_response": result,
        }


class OpenAICompatibleAdapter(BaseMultimodalAdapter):
    """Works for Volcengine Ark (/api/v3), OpenAI-compatible gateways, and future local vLLM/Ollama."""

    def _chat_url(self) -> str:
        base = self.config.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_text: str,
        images: list[tuple[str, bytes]] | None = None,
        max_tokens: int = 8192,
        temperature: float = 0.1,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        if not self.config.model:
            raise ModelAdapterError("未配置模型 / Endpoint ID")

        base_lower = (self.config.base_url or "").lower()
        is_cloud_host = any(host in base_lower for host in ("volces.com", "openai.com", "googleapis.com", "aliyuncs.com", "dashscope", "siliconflow"))
        if not self.config.api_key and (self.config.provider in ("ark", "gemini") or is_cloud_host):
            raise ModelAdapterError("未配置多模态模型 API Key，请先在「系统设置 → 剪辑 AI 模型配置」或 .env 中配置 ARK_API_KEY")

        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"

        user_content: list[dict[str, Any]] = [{"type": "text", "text": user_text}]
        for mime, data in images or []:
            b64 = base64.b64encode(data).decode("ascii")
            user_content.append({
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{b64}"},
            })

        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }

        # Only send response_format / reasoning_effort on first try; gracefully drop if rejected
        use_json_mode = True
        desired_reasoning = (
            reasoning_effort.strip().lower()
            if isinstance(reasoning_effort, str) and reasoning_effort.strip()
            else ("minimal" if self.config.provider == "ark" else None)
        )
        send_reasoning = bool(desired_reasoning and self.config.provider == "ark")
        total_kb = sum(len(d) for _, d in (images or [])) / 1024.0
        img_count = len(images or [])
        last_error: Exception | None = None
        cur_max_tokens = int(max_tokens)
        for attempt in range(3):
            req_payload = dict(payload)
            req_payload["max_tokens"] = cur_max_tokens
            if use_json_mode:
                req_payload["response_format"] = {"type": "json_object"}
            if send_reasoning and desired_reasoning:
                req_payload["reasoning_effort"] = desired_reasoning
            t0 = time.monotonic()
            last_finish_reason = None
            try:
                logger.info("VLM 请求开始: provider=%s model=%s images=%d (%.1f KB) max_tokens=%d reasoning=%s attempt=%d",
                            self.config.provider, self.config.model, img_count, total_kb, cur_max_tokens,
                            desired_reasoning if send_reasoning else "default", attempt + 1)
                with LLM_CONCURRENCY_SEM:
                    with httpx.Client(timeout=self.config.timeout_seconds, trust_env=False) as client:
                        resp = client.post(self._chat_url(), headers=headers, json=req_payload)
                elapsed_ms = round((time.monotonic() - t0) * 1000)
                if resp.status_code == 400 and send_reasoning and "reasoning" in resp.text.lower():
                    send_reasoning = False
                    continue
                if resp.status_code == 400 and use_json_mode and "response_format" in resp.text:
                    use_json_mode = False
                    continue
                if resp.status_code >= 400:
                    detail = resp.text[:400].replace(self.config.api_key or "___NEVER___", "***")
                    raise ModelAdapterError(f"模型接口返回 HTTP {resp.status_code}: {detail}")
                body = resp.json()
                choice = (body.get("choices") or [{}])[0]
                finish_reason = choice.get("finish_reason")
                last_finish_reason = finish_reason
                message = choice.get("message") or {}
                content = message.get("content")
                if isinstance(content, list):
                    content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
                text_out = str(content or "")
                logger.info("VLM 请求完成: provider=%s model=%s status=%d finish=%s chars=%d elapsed=%dms",
                            self.config.provider, self.config.model, resp.status_code, finish_reason, len(text_out), elapsed_ms)
                if not text_out and message.get("reasoning_content"):
                    logger.warning("Model returned empty content with reasoning_content present")
                try:
                    return extract_json_object(text_out)
                except ModelAdapterError as exc:
                    logger.warning("JSON 提取失败: finish=%s len=%d tail=%r err=%s",
                                   finish_reason, len(text_out), text_out[-160:], exc)
                    raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = ModelAdapterError(f"请求模型接口超时或网络失败：{type(exc).__name__}")
                logger.warning("VLM 请求超时/网络失败: attempt=%d err=%s", attempt + 1, type(exc).__name__)
                if attempt < 2:
                    time.sleep(1.5)
                    continue
            except ModelAdapterError as exc:
                last_error = exc
                if last_finish_reason == "length" and attempt < 2:
                    cur_max_tokens = min(16384, max(cur_max_tokens * 2, 8192))
                    logger.warning("VLM 输出被截断 (finish=length)，提升 max_tokens=%d 后重试", cur_max_tokens)
                    continue
                if attempt == 0:
                    use_json_mode = False
                    continue
                break
        assert last_error is not None
        raise last_error


class VolcengineArkAdapter(OpenAICompatibleAdapter):
    """Volcengine Ark (火山引擎方舟) OpenAI-compatible multimodal endpoint adapter."""


class GeminiAdapter(BaseMultimodalAdapter):
    """Google Gemini REST generateContent multimodal adapter."""

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_text: str,
        images: list[tuple[str, bytes]] | None = None,
        max_tokens: int = 8192,
        temperature: float = 0.1,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        if not self.config.api_key:
            raise ModelAdapterError("未配置 Gemini API Key")
        model_id = self.config.model or "gemini-2.5-flash"
        url = f"{self.config.base_url.rstrip('/')}/models/{model_id}:generateContent?key={self.config.api_key}"

        parts: list[dict[str, Any]] = [{"text": user_text}]
        for mime, data in images or []:
            parts.append({
                "inline_data": {
                    "mime_type": mime,
                    "data": base64.b64encode(data).decode("ascii"),
                }
            })

        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_tokens,
                "responseMimeType": "application/json",
            },
        }
        try:
            with LLM_CONCURRENCY_SEM:
                with httpx.Client(timeout=self.config.timeout_seconds, trust_env=True) as client:
                    resp = client.post(url, json=payload)
            if resp.status_code >= 400:
                detail = resp.text[:400].replace(self.config.api_key, "***")
                raise ModelAdapterError(f"Gemini 接口返回 HTTP {resp.status_code}: {detail}")
            body = resp.json()
            candidates = body.get("candidates") or []
            if not candidates:
                raise ModelAdapterError("Gemini 未返回有效候选内容")
            text_parts = (candidates[0].get("content") or {}).get("parts") or []
            joined = "".join(str(p.get("text", "")) for p in text_parts if isinstance(p, dict))
            return extract_json_object(joined)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise ModelAdapterError(f"请求 Gemini 超时或网络失败：{type(exc).__name__}") from exc


def build_adapter(config: AIConfig | None = None) -> BaseMultimodalAdapter:
    cfg = config or get_ai_config()
    if cfg.provider == "ark":
        return VolcengineArkAdapter(cfg)
    if cfg.provider == "gemini":
        return GeminiAdapter(cfg)
    return OpenAICompatibleAdapter(cfg)
