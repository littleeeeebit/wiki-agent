"""Prompt-free session setup on pipes owned by the guarded 1.5.24 launcher."""

from collections import deque
import json
import queue
import threading
import time


class PreviousSessionUnavailable(RuntimeError):
    """The CLI rejected the requested conversation in this launch."""


class Session:
    def __init__(self, streams):
        self.writer = streams[0]
        self.messages = queue.Queue(maxsize=64)
        self.failed = threading.Event()
        self.number = 0
        self.id = self.model = ""
        self.available = set()
        self.options = None
        self.images = False

        def read():
            try:
                while line := streams[1].readline(262145):
                    if len(line) > 262144 or not line.endswith(b"\n"):
                        raise ValueError("Invalid ACP message frame")
                    message = json.loads(line)
                    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                        raise ValueError("Invalid ACP response")
                    self.messages.put_nowait(message)
            except (OSError, ValueError, RecursionError, queue.Full):
                self.failed.set()
            finally:
                try:
                    self.messages.put_nowait(None)
                except queue.Full:
                    self.failed.set()

        def drain():
            try:
                deque(iter(lambda: streams[2].read(4096), b""), maxlen=0)
            except (OSError, ValueError):
                pass

        self.readers = [threading.Thread(target=f, daemon=True) for f in (read, drain)]
        for reader in self.readers:
            reader.start()

    def _next(self, deadline):
        try:
            item = self.messages.get(timeout=max(0, deadline - time.monotonic()))
        except queue.Empty:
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
        payload = {"jsonrpc": "2.0", "id": self.number, "method": method, "params": params}
        self.writer.write(json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n")
        self.writer.flush()
        while time.monotonic() < deadline:
            reply = self._next(deadline)
            if "id" not in reply:
                continue
            if "method" in reply or type(reply["id"]) is not int or reply["id"] != self.number:
                raise RuntimeError("Gemini ACP 세션 준비 중 예상 밖의 요청을 받았습니다")
            if not isinstance(reply.get("result"), dict) or "error" in reply:
                code = (reply.get("error") or {}).get("code")
                if method == "session/load" and code == -32002:
                    raise PreviousSessionUnavailable("Gemini가 이 대화 ID의 재개를 거부했습니다 (ACP -32002)")
                raise RuntimeError(f"Gemini ACP {method} 실패 (코드 {code})")
            return reply["result"]
        raise TimeoutError(f"Gemini ACP {method} 응답 시간이 초과됐습니다")

    def open(self, cwd, endpoint, selected, *, resume=None, images=False):
        init = self._call("initialize", {"protocolVersion": 1, "clientCapabilities": {}}, time.monotonic() + 20)
        if type(init.get("protocolVersion")) is not int or init["protocolVersion"] != 1:
            raise ValueError("Gemini ACP 프로토콜 버전이 다릅니다")
        capabilities = init["agentCapabilities"]
        self.images = capabilities.get("promptCapabilities", {}).get("image") is True
        if images and not self.images:
            raise ValueError("선택한 Gemini 세션이 필요한 이미지 입력을 지원하지 않습니다")
        params = {"cwd": str(cwd), "mcpServers": [endpoint]}
        if resume:
            if capabilities.get("loadSession") is not True:
                raise ValueError("Gemini ACP 세션이 이전 대화 재개를 지원하지 않습니다")
            params["sessionId"] = resume
        info = self._call("session/load" if resume else "session/new", params, time.monotonic() + 20)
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
        deadline = time.monotonic() + 20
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

    def close(self):
        if self.id:
            self._call("session/close", {"sessionId": self.id}, time.monotonic() + 5)
            self.id = ""
