"""ACP session setup and turn streaming on pipes owned by the guarded Antigravity launcher."""

import base64
from collections import deque
import json
from pathlib import Path
import queue
import threading
import time

from common.attachment_ingest import AUDIO_TYPES
from .chat_events import IMAGE_TYPES
from .turn_activity import PromptTimeout


INIT_TIMEOUT = 45.0
SESSION_OPEN_TIMEOUT = 60.0
SET_MODEL_TIMEOUT = 45.0


class PreviousSessionUnavailable(RuntimeError):
    """The CLI rejected the requested conversation in this launch."""


def _permission_option(options) -> object | None:
    items = [o for o in (options or ()) if isinstance(o, dict) and o.get("optionId")]
    for pred in (
        lambda o: o.get("kind") == "allow_always",
        lambda o: o.get("kind") == "allow_once",
        lambda o: "allow" in str(o.get("kind") or ""),
        lambda _: True,
    ):
        found = next((o.get("optionId") for o in items if pred(o)), None)
        if found is not None:
            return found
    return None


class Session:
    def __init__(self, streams, *, allow_permissions: bool = False):
        self.writer = streams[0]
        self._write_lock = threading.Lock()
        self._allow_permissions = bool(allow_permissions)
        self.messages = queue.Queue(maxsize=2048)
        self.failed = threading.Event()
        self.stderr: deque[str] = deque(maxlen=20)
        self.number = 0
        self.id = self.model = ""
        self.available = set()
        self.options = None
        self.images = self.audio = False
        self._pending_instructions = ""

        def enqueue(item):
            while not self.failed.is_set():
                try:
                    self.messages.put(item, timeout=0.2)
                    return
                except queue.Full:
                    continue

        def read():
            try:
                while line := streams[1].readline(4_194_305):
                    if len(line) > 4_194_304 or not line.endswith(b"\n"):
                        raise ValueError("Invalid ACP message frame")
                    message = json.loads(line)
                    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                        raise ValueError("Invalid ACP response")
                    enqueue(message)
            except (OSError, ValueError, RecursionError):
                self.failed.set()
            finally:
                try:
                    self.messages.put_nowait(None)
                except queue.Full:
                    self.failed.set()

        def drain():
            try:
                while chunk := streams[2].read(4096):
                    self.stderr.append(chunk.decode("utf-8", errors="replace"))
            except (OSError, ValueError):
                pass

        self.readers = [threading.Thread(target=f, daemon=True) for f in (read, drain)]
        for reader in self.readers:
            reader.start()

    def _write(self, payload: dict) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n"
        with self._write_lock:
            self.writer.write(encoded)
            self.writer.flush()

    def _next(self, deadline, *, poll: float | None = None):
        remaining = max(0.0, deadline - time.monotonic())
        if not remaining:
            raise TimeoutError("Gemini ACP 세션 응답 시간이 초과됐습니다")
        wait = min(remaining, poll) if poll is not None else remaining
        try:
            item = self.messages.get(timeout=wait)
        except queue.Empty:
            # Recheck MCP activity and human waits before expiring the prompt.
            if poll is not None:
                return False
            raise TimeoutError("Gemini ACP 세션 응답 시간이 초과됐습니다") from None
        if item is None or self.failed.is_set():
            raise RuntimeError("Gemini ACP 연결이 닫혔습니다")
        if item.get("method") == "session/update" and "id" not in item:
            params = item.get("params", {})
            update = params.get("update", {})
            if self.id and params.get("sessionId") == self.id and update.get("sessionUpdate") == "config_option_update":
                self.options = update["configOptions"]
        return item

    def _call(self, method, params, deadline):
        self.number += 1
        rid = self.number
        self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while time.monotonic() < deadline:
            try:
                reply = self._next(deadline)
            except TimeoutError:
                raise TimeoutError(f"Gemini ACP {method} 응답 시간이 초과됐습니다") from None
            if "id" not in reply:
                continue
            if "method" in reply or type(reply["id"]) is not int or reply["id"] != rid:
                raise RuntimeError("Gemini ACP 세션 준비 중 예상 밖의 요청을 받았습니다")
            if not isinstance(reply.get("result"), dict) or "error" in reply:
                code = (reply.get("error") or {}).get("code")
                if method == "session/load" and code == -32002:
                    raise PreviousSessionUnavailable("Gemini가 이 대화 ID의 재개를 거부했습니다 (ACP -32002)")
                raise RuntimeError(f"Gemini ACP {method} 실패 (코드 {code})")
            return reply["result"]
        raise TimeoutError(f"Gemini ACP {method} 응답 시간이 초과됐습니다")

    def open(self, cwd, endpoint, selected, *, resume=None, images=False, instructions=""):
        init = self._call("initialize", {"protocolVersion": 1, "clientCapabilities": {}}, time.monotonic() + INIT_TIMEOUT)
        if type(init.get("protocolVersion")) is not int or init["protocolVersion"] != 1:
            raise ValueError("Gemini ACP 프로토콜 버전이 다릅니다")
        capabilities = init["agentCapabilities"]
        self.audio = capabilities.get("promptCapabilities", {}).get("audio") is True
        self.images = capabilities.get("promptCapabilities", {}).get("image") is True
        if images and not self.images:
            raise ValueError("선택한 Gemini 세션이 필요한 이미지 입력을 지원하지 않습니다")
        params = {"cwd": str(cwd), "mcpServers": [endpoint] if endpoint else []}
        if instructions:
            meta = capabilities.get("_meta")
            vendor = meta.get("antigravity") if isinstance(meta, dict) else None
            system_prompt = vendor.get("systemPrompt") if isinstance(vendor, dict) else None
            if isinstance(system_prompt, dict) and system_prompt.get("append") is True:
                params["_meta"] = {"antigravity": {"systemPrompt": {"append": instructions}}}
            elif "<!-- wiki:model-profile:" in instructions:
                raise ValueError("Gemini ACP에서 모델 지침을 적용하려면 systemPrompt.append 지원이 필요합니다")
            else:
                self._pending_instructions = instructions
        if resume:
            if capabilities.get("loadSession") is not True:
                raise ValueError("Gemini ACP 세션이 이전 대화 재개를 지원하지 않습니다")
            params["sessionId"] = resume
        info = self._call("session/load" if resume else "session/new", params, time.monotonic() + SESSION_OPEN_TIMEOUT)
        self.id = info.get("sessionId", resume)
        if not isinstance(self.id, str) or not self.id or (resume and self.id != resume):
            raise ValueError("Gemini ACP 세션 ID가 요청과 일치하지 않습니다")
        models = info["models"]
        self.available = {m["modelId"] for m in models["availableModels"]}
        self.model = models["currentModelId"]
        self.select(selected)

    def select(self, selected):
        if selected not in self.available:
            raise ValueError("로그인한 Gemini 워커의 모델 목록에 선택한 모델이 없습니다")
        if self.model == selected:
            return
        self.model, self.options = "", None
        deadline = time.monotonic() + SET_MODEL_TIMEOUT
        self._call("session/set_model", {"sessionId": self.id, "modelId": selected}, deadline)
        while self.options is None and time.monotonic() < deadline:
            if "id" in self._next(deadline):
                raise ValueError("Gemini 모델 변경 중 예상 밖의 응답을 받았습니다")
        options = {item["id"]: item["currentValue"] for item in self.options or []}
        family = options.get("model")
        actual = f"{family}-{options['thought_level']}" if "thought_level" in options else family
        if actual != selected:
            raise ValueError("Gemini 워커가 적용한 모델이 선택한 모델과 다릅니다")
        self.model = actual

    def cancel(self):
        if not self.id:
            return
        try:
            self._write({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self.id}})
        except (OSError, ValueError):
            pass

    def _refuse_server_request(self, reply: dict) -> None:
        rid, method = reply.get("id"), reply.get("method")
        if method == "session/request_permission":
            chosen = _permission_option((reply.get("params") or {}).get("options")) if self._allow_permissions else None
            outcome = {"outcome": "selected", "optionId": chosen} if chosen is not None else {"outcome": "cancelled"}
            response = {"jsonrpc": "2.0", "id": rid, "result": {"outcome": outcome}}
        else:
            response = {"jsonrpc": "2.0", "id": rid,
                        "error": {"code": -32601, "message": f"{method} is not supported"}}
        try:
            self._write(response)
        except (OSError, ValueError):
            pass

    def _blocks(self, images, audio, image_blocks) -> list[dict]:
        """The prompt's content blocks: the given blocks, audio files and image files this session supports."""

        blocks = list(image_blocks)
        for path in audio:
            if not self.audio:
                raise ValueError("오디오 입력을 지원하지 않습니다")
            blocks.append({"type": "audio", "mimeType": AUDIO_TYPES[Path(path).suffix.lower()],
                           "data": base64.b64encode(Path(path).read_bytes()).decode("ascii")})
        if images:
            if not self.images:
                raise ValueError("선택한 Gemini 세션이 필요한 이미지 입력을 지원하지 않습니다")
            for image in images:
                path = Path(image)
                mime = IMAGE_TYPES.get(path.suffix.lower())
                if not mime:
                    raise ValueError(f"지원하지 않는 이미지 형식입니다: {path.suffix}")
                blocks.append({"type": "image", "mimeType": mime,
                               "data": base64.b64encode(path.read_bytes()).decode("ascii")})
        return blocks

    def prompt(self, text: str, images=(), *, audio=(), image_blocks=(), on_update=None, cancel_event=None,
               is_waiting=None, last_activity=None, timeout: float = 600.0) -> dict:
        if not self.id:
            raise RuntimeError("열려 있는 Gemini ACP 세션이 없습니다")
        blocks = self._blocks(images, audio, image_blocks)
        if self._pending_instructions:
            text = self._pending_instructions + "\n\n" + text
        blocks.append({"type": "text", "text": text})
        self.number += 1
        rid = self.number
        self._write({"jsonrpc": "2.0", "id": rid, "method": "session/prompt",
                     "params": {"sessionId": self.id, "prompt": blocks}})
        deadline = time.monotonic() + timeout
        cancelled_sent = False
        while True:
            if cancel_event is not None and cancel_event.is_set():
                if not cancelled_sent:
                    self.cancel()
                    cancelled_sent = True
                    deadline = min(deadline, time.monotonic() + 3.0)
            if is_waiting is not None and is_waiting() and not cancelled_sent:
                deadline = max(deadline, time.monotonic() + timeout)
            if last_activity is not None and not cancelled_sent:
                deadline = max(deadline, last_activity() + timeout)
            try:
                reply = self._next(deadline, poll=0.2)
            except TimeoutError:
                raise PromptTimeout(f"Gemini ACP session/prompt에서 {timeout:g}초 동안 응답이 없었습니다") from None
            if reply is False:
                continue
            if "method" in reply and "id" in reply:
                self._refuse_server_request(reply)
                continue
            if "id" not in reply:
                if reply.get("method") == "session/update":
                    params = reply.get("params") or {}
                    if params.get("sessionId") in (None, self.id):
                        if not cancelled_sent:
                            deadline = time.monotonic() + timeout
                        if on_update is not None:
                            on_update(params.get("update") or {})
                continue
            if type(reply["id"]) is not int or reply["id"] != rid:
                continue
            if "error" in reply:
                error = reply.get("error") or {}
                code = error.get("code")
                detail = error.get("message") or ""
                raise RuntimeError(f"Gemini ACP session/prompt 실패 ({code}): {detail}".strip())
            result = reply.get("result")
            if not isinstance(result, dict):
                raise RuntimeError("Gemini ACP session/prompt 응답 형식이 올바르지 않습니다")
            self._pending_instructions = ""
            return result

    def close(self):
        if self.id:
            self._call("session/close", {"sessionId": self.id}, time.monotonic() + 5)
            self.id = ""
