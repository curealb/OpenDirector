"""Chat Completions streaming, including provider-specific thinking parameters."""

from base64 import b64encode
import json
import logging
from urllib.parse import urlsplit

import httpx

from opendirector.integrations.http_settings import MODEL_HTTP_HOOKS, trust_environment

from opendirector.domain.projects import ProjectError
from opendirector.integrations.generation_errors import checked, provider_failure, transport_failure


logger = logging.getLogger(__name__)

CHAT_MAX_TOKENS = 8192
DEEPSEEK_THINKING_HEADROOM = {
    "low": 16384,
    "high": 24576,
    "max": 49152,
}
DEEPSEEK_THINKING_MAX_TOKENS_CAP = 65536
DEEPSEEK_THINKING_MAX_EFFORT_CAP = 131072
MAX_TOOL_CALLS_PER_STEP = 16


def model_studio(config: dict) -> bool:
    host = urlsplit(config["url"]).hostname or ""
    return host.endswith((".aliyuncs.com", ".alibabacloud.com")) and (
        host.startswith("dashscope") or ".maas." in host
    )


def chat_audio_input(config: dict, data: bytes, audio_format: str) -> dict:
    encoded = b64encode(data).decode("ascii")
    if model_studio(config):
        mime = "audio/mpeg" if audio_format == "mp3" else "audio/wav"
        encoded = f"data:{mime};base64,{encoded}"
    return {"type": "input_audio", "input_audio": {"data": encoded, "format": audio_format}}


_OPENAI_HIGH_CAP_PREFIXES = ("gpt-5", "gpt-6", "o1", "o3", "o4")
_DEEPSEEK_HIGH_CAP_TAGS = ("flash", "reasoner", "v4")


def _is_openai_high_cap_model(model_id: str) -> bool:
    return model_id.rsplit("/", 1)[-1].lower().startswith(_OPENAI_HIGH_CAP_PREFIXES)


def _is_deepseek_high_cap_model(model_id: str) -> bool:
    low = model_id.lower()
    return any(tag in low for tag in _DEEPSEEK_HIGH_CAP_TAGS)


def _uses_max_completion_tokens(hostname: str | None, model_id: str) -> bool:
    if hostname == "api.openai.com":
        return True
    return _is_openai_high_cap_model(model_id)


def _uses_openai_responses_for_tools(config: dict) -> bool:
    hostname = (urlsplit(str(config.get("url") or "")).hostname or "").lower()
    name = str(config.get("modelId") or "").rsplit("/", 1)[-1].lower()
    return hostname == "api.openai.com" and name.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))


def _build_responses_payload(config: dict, payload: dict) -> dict:
    instructions_parts: list[str] = []
    input_items: list[dict] = []

    for msg in payload.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "")
        content = msg.get("content")
        if role in {"system", "developer"}:
            if isinstance(content, str) and content.strip():
                instructions_parts.append(content.strip())
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") in {"text", "input_text"} and part.get("text"):
                        instructions_parts.append(str(part["text"]))
            continue

        if role == "user":
            if isinstance(content, str):
                input_items.append({"role": "user", "content": content})
            elif isinstance(content, list):
                converted: list[dict] = []
                for part in content:
                    if not isinstance(part, dict):
                        continue
                    ptype = part.get("type")
                    if ptype in {"text", "input_text"} and isinstance(part.get("text"), str):
                        converted.append({"type": "input_text", "text": part["text"]})
                    elif ptype == "image_url":
                        img = part.get("image_url")
                        img_url = img.get("url") if isinstance(img, dict) else (img if isinstance(img, str) else None)
                        if isinstance(img_url, str) and img_url:
                            converted.append({"type": "input_image", "image_url": img_url})
                    elif ptype == "input_image" and isinstance(part.get("image_url"), str):
                        converted.append({"type": "input_image", "image_url": part["image_url"]})
                if converted:
                    input_items.append({"role": "user", "content": converted})
            continue

        if role == "assistant":
            if isinstance(content, str) and content:
                input_items.append({"role": "assistant", "content": content})
            for tc in msg.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                call_id = str(tc.get("id") or "")
                fn_name = str(fn.get("name") or "")
                raw_args = fn.get("arguments")
                args_str = raw_args if isinstance(raw_args, str) else json.dumps(raw_args or {}, ensure_ascii=False)
                if call_id and fn_name:
                    input_items.append({
                        "type": "function_call",
                        "call_id": call_id,
                        "name": fn_name,
                        "arguments": args_str,
                    })
            continue

        if role == "tool":
            call_id = str(msg.get("tool_call_id") or "")
            if call_id:
                output_str = content if isinstance(content, str) else json.dumps(content or "", ensure_ascii=False)
                input_items.append({
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": output_str,
                })

    responses_tools: list[dict] = []
    for tool in payload.get("tools") or []:
        if not isinstance(tool, dict):
            continue
        if tool.get("type") == "function" and isinstance(tool.get("function"), dict):
            fn = tool["function"]
            responses_tools.append({
                "type": "function",
                "name": str(fn.get("name") or ""),
                "description": str(fn.get("description") or ""),
                "parameters": fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {"type": "object", "properties": {}},
            })
        elif tool.get("type") == "function" and tool.get("name"):
            responses_tools.append(tool)

    max_out = payload.get("max_completion_tokens") or payload.get("max_tokens") or CHAT_MAX_TOKENS
    req: dict = {
        "model": payload.get("model") or config["modelId"],
        "input": input_items,
        "stream": True,
        "store": False,
        "max_output_tokens": max_out,
    }
    if instructions_parts:
        req["instructions"] = "\n\n".join(instructions_parts)
    if responses_tools:
        req["tools"] = responses_tools
        if payload.get("tool_choice") is not None:
            req["tool_choice"] = payload["tool_choice"]

    effort = payload.get("reasoning_effort")
    if isinstance(effort, str) and effort in {"low", "medium", "high"}:
        req["reasoning"] = {"effort": effort}
    return req


def token_limit_field(config: dict) -> str:
    return "max_completion_tokens" if _uses_max_completion_tokens(urlsplit(config["url"]).hostname, str(config["modelId"])) else "max_tokens"


STRUCTURED_OUTPUT_HOSTS = frozenset({
    "api.deepseek.com",
    "api.openai.com",
    "api.anthropic.com",
    "open.bigmodel.cn",
    "dashscope.aliyuncs.com",
    "api.moonshot.cn",
    "api.kimi.com",
    "ark.cn-beijing.volces.com",
    "api.atlascloud.ai",
})

def structured_output_max_tokens(config: dict, thinking: str | None = None) -> int:
    hostname = (urlsplit(str(config.get("url") or "")).hostname or "").lower()
    model_id = str(config.get("modelId") or "").lower()
    thinking_level = (thinking or "auto").strip().lower()
    thinking_off = thinking_level in {"off", "none", "disabled"}
    if token_limit_field(config) == "max_completion_tokens":
        return 65536 if thinking_level == "high" else 32768
    if hostname == "api.deepseek.com" or "deepseek" in model_id:
        high_cap_model = _is_deepseek_high_cap_model(model_id)
        if thinking_off:
            return 32768 if high_cap_model else 16384
        if high_cap_model and thinking_level == "high":
            return 131072
        return 65536 if high_cap_model else 32768
    if hostname in STRUCTURED_OUTPUT_HOSTS:
        return 16384
    return CHAT_MAX_TOKENS


def gateway_max_tokens(config: dict, thinking: str | None = None) -> int:
    hostname = (urlsplit(str(config.get("url") or "")).hostname or "").lower()
    model_id = str(config.get("modelId") or "").lower()
    thinking_level = (thinking or "auto").strip().lower()
    if hostname == "api.openai.com" and _is_openai_high_cap_model(model_id):
        return 65536 if thinking_level == "high" else 32768
    if hostname == "api.deepseek.com":
        return structured_output_max_tokens(config, thinking_level)
    return CHAT_MAX_TOKENS


def gateway_chat_payload(config: dict, messages: list[dict], thinking: str = "auto") -> dict:
    return chat_payload(
        config,
        messages,
        thinking,
        max_tokens=gateway_max_tokens(config, thinking),
        reserve_reasoning=True,
    )


def gateway_output_limit(config: dict, thinking: str = "auto") -> tuple[str, int]:
    field = token_limit_field(config)
    payload = gateway_chat_payload(config, [], thinking)
    return field, int(payload[field])


def chat_payload(
    config: dict,
    messages: list[dict],
    thinking: str,
    *,
    max_tokens: int | None = None,
    reserve_reasoning: bool | None = None,
) -> dict:
    hostname = urlsplit(config["url"]).hostname
    model_id_lower = str(config.get("modelId") or "").lower()
    token_field = token_limit_field(config)
    requested_tokens = CHAT_MAX_TOKENS if max_tokens is None else max_tokens
    value = {"model": config["modelId"], "messages": messages, "stream": True, token_field: requested_tokens}
    thinking_map = {"auto": "high", "low": "low", "medium": "high", "high": "max"}
    thinking_disabled = thinking in {"off", "none", "disabled"}
    if model_studio(config) and "omni" in config["modelId"].casefold():
        value["modalities"] = ["text"]
    if hostname == "api.deepseek.com":
        if thinking_disabled:
            value["thinking"] = {"type": "disabled"}
        else:
            effort = thinking_map.get(thinking, thinking_map["auto"])
            value.update(thinking={"type": "enabled"}, reasoning_effort=effort)
            if reserve_reasoning:
                headroom = DEEPSEEK_THINKING_HEADROOM.get(effort, 24576)
                cap = (
                    DEEPSEEK_THINKING_MAX_EFFORT_CAP
                    if effort == "max" and _is_deepseek_high_cap_model(model_id_lower)
                    else DEEPSEEK_THINKING_MAX_TOKENS_CAP
                )
                value[token_field] = min(
                    cap,
                    max(requested_tokens, requested_tokens + headroom),
                )
    elif hostname == "open.bigmodel.cn":
        # GLM reasoning_effort accepts only low, high and max. Omit the parameter for
        # auto so the provider default applies, and fall back to high for unknown levels.
        if not thinking_disabled and thinking != "auto":
            value["reasoning_effort"] = thinking_map.get(thinking, thinking_map["auto"])
    elif hostname == "api.atlascloud.ai":
        # The gateway fronts many model families and some (Qwen) reject low and medium
        # with a 400. Only high is accepted everywhere, so other levels use the model default.
        if thinking == "high":
            value["reasoning_effort"] = "high"
    else:
        if thinking_disabled and "deepseek" in model_id_lower:
            value["thinking"] = {"type": "disabled"}
        elif not thinking_disabled and thinking != "auto":
            value["reasoning_effort"] = thinking
    if len(json.dumps(value, ensure_ascii=False).encode()) > 48 * 1024 * 1024:
        raise ProjectError("对话及参考图片过大，请在新项目中继续或减少参考图片。", 413)
    return value


class ChatCompletions:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport

    async def _stream_responses(self, config: dict, payload: dict):
        url = config["url"].rstrip("/") + "/responses"
        req_payload = _build_responses_payload(config, payload)
        tool_mode = bool(req_payload.get("tools"))
        try:
            async with httpx.AsyncClient(
                event_hooks=MODEL_HTTP_HOOKS,
                transport=self.transport,
                trust_env=trust_environment(config["url"], config=config),
                timeout=httpx.Timeout(120, connect=15),
                follow_redirects=False,
            ) as client:
                async with client.stream(
                    "POST",
                    url,
                    headers=({"Authorization": f"Bearer {config['apiKey']}"} if config.get("apiKey") and config.get("authMode") != "none" else {}),
                    json=req_payload,
                ) as response:
                    if response.status_code != 200:
                        await checked(response, stage="submit", secrets=(config.get("apiKey", ""),))
                    finished = False
                    thinking_sent = False
                    answer = ""
                    content_chars = 0
                    call_order: list[str] = []
                    calls_by_item: dict[str, dict] = {}
                    reported_chars: dict[str, int] = {}

                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if not data or data == "[DONE]" or not data.startswith("{"):
                            continue
                        value = json.loads(data)
                        if not isinstance(value, dict):
                            continue
                        etype = value.get("type")

                        if etype in {"error", "response.failed"}:
                            err_obj = value.get("error") or (value.get("response") or {}).get("error") or value
                            raise provider_failure(
                                {"error": err_obj} if isinstance(err_obj, dict) else value,
                                stage="submit",
                                headers=response.headers,
                                http_status=response.status_code,
                                secrets=(config.get("apiKey", ""),),
                            )

                        if etype in {"response.reasoning_summary_text.delta", "response.reasoning_text.delta"}:
                            if not thinking_sent:
                                thinking_sent = True
                                yield {"type": "thinking"}
                            continue

                        if etype == "response.output_item.added":
                            item = value.get("item") if isinstance(value.get("item"), dict) else {}
                            itype = item.get("type")
                            if itype == "reasoning":
                                if not thinking_sent:
                                    thinking_sent = True
                                    yield {"type": "thinking"}
                            elif itype == "function_call" and tool_mode:
                                item_id = str(item.get("id") or item.get("call_id") or f"fc-{len(call_order)}")
                                call_id = str(item.get("call_id") or item_id)
                                fn_name = str(item.get("name") or "")
                                init_args = str(item.get("arguments") or "")
                                if len(call_id) > 200 or len(fn_name) > 100 or len(init_args) > 1024 * 1024:
                                    raise ProjectError("工具调用参数超过上限。", 502)
                                if item_id not in calls_by_item:
                                    if len(call_order) >= MAX_TOOL_CALLS_PER_STEP:
                                        raise ProjectError("模型返回的工具调用无效或过多。", 502)
                                    call_order.append(item_id)
                                    calls_by_item[item_id] = {
                                        "id": call_id,
                                        "type": "function",
                                        "function": {"name": fn_name, "arguments": init_args},
                                    }
                                    reported_chars[item_id] = len(init_args)
                                if fn_name:
                                    yield {
                                        "type": "tool_call_delta",
                                        "id": call_id,
                                        "name": fn_name,
                                        "chars": len(init_args),
                                    }
                            continue

                        if etype == "response.function_call_arguments.delta" and tool_mode:
                            item_id = str(value.get("item_id") or (call_order[-1] if call_order else ""))
                            delta_str = value.get("delta")
                            if item_id in calls_by_item and isinstance(delta_str, str) and delta_str:
                                call = calls_by_item[item_id]
                                call["function"]["arguments"] += delta_str
                                cur_len = len(call["function"]["arguments"])
                                if cur_len > 1024 * 1024:
                                    raise ProjectError("工具调用参数超过上限。", 502)
                                if cur_len - reported_chars.get(item_id, 0) >= 800:
                                    reported_chars[item_id] = cur_len
                                    yield {
                                        "type": "tool_call_delta",
                                        "id": call["id"],
                                        "name": call["function"]["name"],
                                        "chars": cur_len,
                                    }
                            continue

                        if etype == "response.function_call_arguments.done" and tool_mode:
                            item_id = str(value.get("item_id") or (call_order[-1] if call_order else ""))
                            done_args = value.get("arguments")
                            if item_id in calls_by_item and isinstance(done_args, str):
                                if len(done_args) > 1024 * 1024:
                                    raise ProjectError("工具调用参数超过上限。", 502)
                                calls_by_item[item_id]["function"]["arguments"] = done_args
                            continue

                        if etype == "response.output_item.done" and tool_mode:
                            item = value.get("item") if isinstance(value.get("item"), dict) else {}
                            if item.get("type") == "function_call":
                                item_id = str(item.get("id") or item.get("call_id") or "")
                                call_id = str(item.get("call_id") or item_id)
                                fn_name = str(item.get("name") or "")
                                fn_args = str(item.get("arguments") or "")
                                if len(call_id) > 200 or len(fn_name) > 100 or len(fn_args) > 1024 * 1024:
                                    raise ProjectError("工具调用参数超过上限。", 502)
                                if item_id not in calls_by_item:
                                    if len(call_order) >= MAX_TOOL_CALLS_PER_STEP:
                                        raise ProjectError("模型返回的工具调用无效或过多。", 502)
                                    call_order.append(item_id)
                                    calls_by_item[item_id] = {
                                        "id": call_id,
                                        "type": "function",
                                        "function": {"name": fn_name, "arguments": fn_args},
                                    }
                                else:
                                    if call_id:
                                        calls_by_item[item_id]["id"] = call_id
                                    if fn_name:
                                        calls_by_item[item_id]["function"]["name"] = fn_name
                                    if fn_args:
                                        calls_by_item[item_id]["function"]["arguments"] = fn_args
                            continue

                        if etype == "response.output_text.delta":
                            text = value.get("delta")
                            if isinstance(text, str) and text:
                                content_chars += len(text)
                                if tool_mode:
                                    answer += text
                                yield {"type": "delta", "text": text}
                            continue

                        if etype in {"response.completed", "response.incomplete"}:
                            resp_obj = value.get("response") if isinstance(value.get("response"), dict) else {}
                            status = resp_obj.get("status")
                            if etype == "response.incomplete" or status == "incomplete":
                                inc = resp_obj.get("incomplete_details") if isinstance(resp_obj.get("incomplete_details"), dict) else {}
                                reason = inc.get("reason")
                                if reason == "content_filter":
                                    raise ProjectError(
                                        "模型回复被内容安全规则拦截，请调整描述后重试。",
                                        502,
                                        code="chat_content_filtered",
                                    )
                                if thinking_sent and content_chars == 0 and not call_order:
                                    raise ProjectError(
                                        "模型思考内容达到最大输出长度上限，未能输出正文，请增大最大输出长度或调低思考强度后重试。",
                                        502,
                                        code="chat_thinking_length_limit",
                                    )
                                raise ProjectError(
                                    "模型回复达到最大输出长度限制而提前截断，已生成内容已保留，请增大最大输出长度后重试。",
                                    502,
                                    code="chat_output_length_limit",
                                )
                            if tool_mode and not call_order:
                                for item in resp_obj.get("output") or []:
                                    if isinstance(item, dict) and item.get("type") == "function_call":
                                        if len(call_order) >= MAX_TOOL_CALLS_PER_STEP:
                                            raise ProjectError("模型返回的工具调用无效或过多。", 502)
                                        item_id = str(item.get("id") or item.get("call_id") or f"fc-{len(call_order)}")
                                        call_id = str(item.get("call_id") or item_id)
                                        call_name = str(item.get("name") or "")
                                        call_args = str(item.get("arguments") or "{}")
                                        if len(call_id) > 200 or len(call_name) > 100 or len(call_args) > 1024 * 1024:
                                            raise ProjectError("工具调用参数超过上限。", 502)
                                        call_order.append(item_id)
                                        calls_by_item[item_id] = {
                                            "id": call_id,
                                            "type": "function",
                                            "function": {
                                                "name": call_name,
                                                "arguments": call_args,
                                            },
                                        }
                            finished = True
                            break

                    if not finished:
                        raise ProjectError("模型连接意外结束，已生成内容已保留。", 502)
                    if tool_mode:
                        message: dict = {"role": "assistant", "content": answer or None}
                        if call_order:
                            message["tool_calls"] = [calls_by_item[item_id] for item_id in call_order]
                            if any(not call["id"] or not call["function"]["name"] for call in message["tool_calls"]):
                                raise ProjectError("模型工具调用不完整，未执行。", 502)
                        yield {"type": "assistant_message", "message": message}
        except httpx.TimeoutException:
            raise transport_failure("submit", timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure("submit", status=502) from None
        except (ValueError, TypeError, KeyError, AttributeError):
            raise ProjectError("模型返回了无法识别的流式数据，请检查 Responses API 兼容性。", 502) from None

    async def stream(self, config: dict, payload: dict):
        if payload.get("tools") and _uses_openai_responses_for_tools(config):
            async for event in self._stream_responses(config, payload):
                yield event
            return

        url = config["url"].rstrip("/") + "/chat/completions"
        hostname = (urlsplit(str(config.get("url") or "")).hostname or "").lower()
        # No automatic retry: retrying a paid request after a timeout can duplicate it.
        try:
            async with httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=self.transport, trust_env=trust_environment(config['url'], config=config), timeout=httpx.Timeout(120, connect=15), follow_redirects=False) as client:
                async with client.stream("POST", url, headers=({"Authorization": f"Bearer {config['apiKey']}"} if config.get("apiKey") and config.get("authMode") != "none" else {}), json=payload) as response:
                    if response.status_code != 200:
                        await checked(response, stage='submit', secrets=(config.get('apiKey', ''),))
                    finished = False
                    thinking_sent = False
                    tool_mode = bool(payload.get("tools"))
                    answer, reasoning, calls = "", "", {}
                    announced_calls: set[int] = set()
                    reported_call_chars: dict[int, int] = {}
                    reasoning_chars = 0
                    content_chars = 0
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            if not finished:
                                raise ProjectError("模型流在完成标记前结束，请重试。", 502)
                            break
                        if not data or not data.startswith("{"):
                            continue
                        value = json.loads(data)
                        if value.get("error"):
                            raise provider_failure(value, stage='submit', headers=response.headers,
                                http_status=response.status_code, secrets=(config.get('apiKey', ''),))
                        choices = value.get("choices", [])
                        if not choices:
                            continue
                        choice = choices[0]
                        delta = choice.get("delta", {})
                        reasoning_piece = delta.get("reasoning_content")
                        if isinstance(reasoning_piece, str) and reasoning_piece:
                            reasoning_chars += len(reasoning_piece)
                            if not thinking_sent:
                                thinking_sent = True
                                yield {"type": "thinking"}
                            if tool_mode:
                                reasoning += reasoning_piece
                                if len(reasoning) > 1_000_000:
                                    raise ProjectError("模型思考内容超过本次执行上限。", 502)
                        for part in delta.get("tool_calls") or []:
                            index = part["index"]
                            if not tool_mode or not isinstance(index, int) or not 0 <= index < MAX_TOOL_CALLS_PER_STEP:
                                raise ProjectError("模型返回的工具调用无效或过多。", 502)
                            call = calls.setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                            call["id"] += part.get("id") or ""
                            function = part.get("function") or {}
                            call["function"]["name"] += function.get("name") or ""
                            call["function"]["arguments"] += function.get("arguments") or ""
                            arg_len = len(call["function"]["arguments"])
                            if len(call["id"]) > 200 or len(call["function"]["name"]) > 100 or arg_len > 1024 * 1024:
                                raise ProjectError("工具调用参数超过上限。", 502)
                            if call["id"] and call["function"]["name"]:
                                if index not in announced_calls:
                                    announced_calls.add(index)
                                    reported_call_chars[index] = arg_len
                                    yield {
                                        "type": "tool_call_delta",
                                        "id": call["id"],
                                        "name": call["function"]["name"],
                                        "chars": arg_len,
                                    }
                                elif arg_len - reported_call_chars.get(index, 0) >= 800:
                                    reported_call_chars[index] = arg_len
                                    yield {
                                        "type": "tool_call_delta",
                                        "id": call["id"],
                                        "name": call["function"]["name"],
                                        "chars": arg_len,
                                    }
                        text = delta.get("content")
                        if isinstance(text, str) and text:
                            content_chars += len(text)
                            if tool_mode:
                                answer += text
                            yield {"type": "delta", "text": text}
                        reason = choice.get("finish_reason")
                        if reason:
                            if reason != "stop" and not (tool_mode and reason == "tool_calls" and calls):
                                logger.warning(
                                    "chat_completions.incomplete model=%s finish_reason=%r max_tokens=%s thinking_sent=%s reasoning_chars=%d content_chars=%d",
                                    payload.get("model"),
                                    reason,
                                    payload.get("max_tokens") or payload.get("max_completion_tokens"),
                                    thinking_sent,
                                    reasoning_chars,
                                    content_chars,
                                )
                                if reason == "length":
                                    if thinking_sent and content_chars == 0 and not calls:
                                        raise ProjectError(
                                            "模型思考内容达到最大输出长度上限，未能输出正文，请增大最大输出长度或调低思考强度后重试。",
                                            502,
                                            code="chat_thinking_length_limit",
                                        )
                                    raise ProjectError(
                                        "模型回复达到最大输出长度限制而提前截断，已生成内容已保留，请增大最大输出长度后重试。",
                                        502,
                                        code="chat_output_length_limit",
                                    )
                                if reason == "content_filter":
                                    raise ProjectError(
                                        "模型回复被内容安全规则拦截，请调整描述后重试。",
                                        502,
                                        code="chat_content_filtered",
                                    )
                                raise ProjectError(
                                    "模型回复未正常完成（可能达到长度限制或被内容规则拦截），已生成内容已保留。",
                                    502,
                                    code="chat_incomplete_response",
                                )
                            finished = True
                    if not finished:
                        raise ProjectError("模型连接意外结束，已生成内容已保留。", 502)
                    if tool_mode:
                        message: dict = {"role": "assistant", "content": answer or None}
                        if reasoning or hostname == "api.deepseek.com":
                            message["reasoning_content"] = reasoning
                        if calls:
                            message["tool_calls"] = [calls[index] for index in sorted(calls)]
                            if any(not call["id"] or not call["function"]["name"] for call in message["tool_calls"]):
                                raise ProjectError("模型工具调用不完整，未执行。", 502)
                        yield {"type": "assistant_message", "message": message}
        except httpx.TimeoutException:
            raise transport_failure('submit', timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure('submit', status=502) from None
        except (ValueError, TypeError, KeyError, AttributeError):
            raise ProjectError("模型返回了无法识别的流式数据，请检查 Chat Completions 兼容性。", 502) from None
