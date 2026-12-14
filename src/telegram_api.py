import json
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional


class TelegramClient:
    def __init__(self, token: str):
        self.token = token.strip()
        self.base_url = f"https://api.telegram.org/bot{self.token}"
        # Menu sempre no fim: quem usa define menu_markup; as respostas nao carregam o menu,
        # e fechar_menu() apaga o menu anterior e manda um so, por ultimo.
        self.menu_markup: Optional[Dict[str, Any]] = None
        self.menu_texto = "📌 <b>Menu</b>"
        self.menu_ids: Dict[str, int] = {}
        self._precisa_menu: set = set()
        self._mandando_menu = False

    def _filtra_menu(self, chat_id: str, reply_markup: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if self.menu_markup is None or self._mandando_menu:
            return reply_markup
        self._precisa_menu.add(str(chat_id).strip())
        return None if reply_markup == self.menu_markup else reply_markup

    def fechar_menu(self) -> None:
        """Apaga o menu velho e manda o menu novo por ultimo em cada chat que recebeu mensagem."""
        if self.menu_markup is None:
            return
        for chat in list(self._precisa_menu):
            antigo = self.menu_ids.get(chat)
            if antigo:
                self._call("deleteMessage", {"chat_id": chat, "message_id": int(antigo)}, retries=1)
            self._mandando_menu = True
            try:
                res = self._call("sendMessage", {"chat_id": chat, "text": self.menu_texto, "parse_mode": "HTML",
                                                 "reply_markup": self.menu_markup, "disable_notification": True})
            finally:
                self._mandando_menu = False
            if res.get("ok"):
                self.menu_ids[chat] = res["result"]["message_id"]
        self._precisa_menu.clear()

    def _call(
        self,
        method: str,
        payload: Optional[Dict[str, Any]] = None,
        retries: int = 3,
        http_timeout: int = 25,
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/{method}"
        data = None
        headers = {
            "User-Agent": "MonitoramentoJP/1.0",
            "Connection": "close",
        }
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"

        last_err: Optional[Exception] = None
        for attempt in range(1, retries + 1):
            try:
                req = urllib.request.Request(url, data=data, headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=http_timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                err_body = ""
                try:
                    err_body = e.read().decode("utf-8", errors="ignore")
                except Exception:
                    pass
                print(f"[telegram] HTTP {e.code} em {method}: {err_body or e}")
                # Se falhou por HTML malformado, tenta novamente sem parse_mode
                if e.code == 400 and payload and payload.get("parse_mode"):
                    fallback_payload = dict(payload)
                    fallback_payload.pop("parse_mode", None)
                    return self._call(method, fallback_payload, retries=1)
                return {"ok": False, "description": err_body or str(e)}
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
                last_err = e
                print(f"[telegram] Tentativa {attempt}/{retries} falhou em {method}: {e}")
                if attempt < retries:
                    time.sleep(1.5 * attempt)
        return {"ok": False, "description": str(last_err)}

    def send_message(
        self,
        chat_id: str,
        text: str,
        reply_markup: Optional[Dict[str, Any]] = None,
        disable_web_page_preview: bool = True,
        reply_to_message_id: Optional[int] = None,
        parse_mode: Optional[str] = "HTML",
        preview_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        reply_markup = self._filtra_menu(chat_id, reply_markup)
        # Mensagem maior que o limite do Telegram (4096): divide por linha em varias partes,
        # sem cortar nada no meio; os botoes vao so na ultima parte.
        if len(text) > 3900:
            parts: List[str] = []
            cur = ""
            for line in text.split("\n"):
                while len(line) > 3800:
                    if cur:
                        parts.append(cur)
                        cur = ""
                    parts.append(line[:3800])
                    line = line[3800:]
                if len(cur) + len(line) + 1 > 3800:
                    parts.append(cur)
                    cur = line
                else:
                    cur = f"{cur}\n{line}" if cur else line
            if cur.strip():
                parts.append(cur)
            res: Dict[str, Any] = {"ok": False}
            for i, part in enumerate(parts):
                last = i == len(parts) - 1
                res = self.send_message(
                    chat_id,
                    part if i == 0 else f"<i>(continuação {i + 1}/{len(parts)})</i>\n{part}",
                    reply_markup=reply_markup if last else None,
                    disable_web_page_preview=disable_web_page_preview,
                    reply_to_message_id=reply_to_message_id if i == 0 else None,
                    parse_mode=parse_mode,
                )
            return res

        payload: Dict[str, Any] = {
            "chat_id": str(chat_id).strip(),
            "text": text,
            "disable_web_page_preview": disable_web_page_preview,
        }
        if preview_url:  # card com a previa GRANDE da pagina (foto do site) em cima do texto
            payload.pop("disable_web_page_preview", None)
            payload["link_preview_options"] = {"url": preview_url, "prefer_large_media": True, "show_above_text": True}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        if reply_to_message_id is not None:
            payload["reply_to_message_id"] = reply_to_message_id
        res = self._call("sendMessage", payload)
        time.sleep(0.8)
        return res

    def send_photo(
        self,
        chat_id: str,
        photo_url: str,
        caption: str = "",
        reply_markup: Optional[Dict[str, Any]] = None,
        parse_mode: Optional[str] = "HTML",
    ) -> Dict[str, Any]:
        """Manda a foto pelo link (o Telegram baixa). Legenda ate 1024 caracteres."""
        reply_markup = self._filtra_menu(chat_id, reply_markup)
        payload: Dict[str, Any] = {"chat_id": str(chat_id).strip(), "photo": photo_url, "caption": caption[:1024]}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        res = self._call("sendPhoto", payload)
        time.sleep(0.8)
        return res

    def edit_message_text(
        self,
        chat_id: str,
        message_id: int,
        text: str,
        reply_markup: Optional[Dict[str, Any]] = None,
        disable_web_page_preview: bool = True,
        parse_mode: Optional[str] = "HTML",
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "chat_id": str(chat_id).strip(),
            "message_id": message_id,
            "text": text,
            "disable_web_page_preview": disable_web_page_preview,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return self._call("editMessageText", payload)

    def send_voice(
        self,
        chat_id: str,
        audio_path: str,
        caption: str = "",
        reply_markup: Optional[Dict[str, Any]] = None,
        reply_to_message_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Manda um MP3 como mensagem de voz (toca direto no Telegram, com 1,5x/2x)."""
        import uuid
        reply_markup = self._filtra_menu(chat_id, reply_markup)

        boundary = "----JP" + uuid.uuid4().hex
        campos: Dict[str, str] = {"chat_id": str(chat_id).strip()}
        if caption:
            campos["caption"] = caption[:1000]
            campos["parse_mode"] = "HTML"
        if reply_markup is not None:
            campos["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
        if reply_to_message_id is not None:
            campos["reply_to_message_id"] = str(reply_to_message_id)
        corpo = b""
        for k, v in campos.items():
            corpo += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n").encode("utf-8")
        with open(audio_path, "rb") as fh:
            dados = fh.read()
        corpo += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"voice\"; filename=\"boletim.mp3\"\r\n"
                  f"Content-Type: audio/mpeg\r\n\r\n").encode("utf-8") + dados + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(
            f"{self.base_url}/sendVoice", data=corpo, method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "User-Agent": "MonitoramentoJP/1.0"},
        )
        for tentativa in range(1, 4):
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                corpo_erro = e.read().decode("utf-8", errors="ignore")
                print(f"[telegram] HTTP {e.code} em sendVoice: {corpo_erro}")
                return {"ok": False, "description": corpo_erro}
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
                print(f"[telegram] sendVoice tentativa {tentativa}/3: {e}")
                time.sleep(1.5 * tentativa)
        return {"ok": False, "description": "falha de rede ao enviar audio"}

    def delete_message(self, chat_id: str, message_id: int) -> Dict[str, Any]:
        return self._call("deleteMessage", {"chat_id": str(chat_id).strip(), "message_id": int(message_id)}, retries=1)

    def answer_callback_query(self, callback_query_id: str, text: str = "", show_alert: bool = False) -> Dict[str, Any]:
        payload = {
            "callback_query_id": callback_query_id,
            "text": text[:190],
            "show_alert": show_alert,
        }
        return self._call("answerCallbackQuery", payload)

    def pin_chat_message(self, chat_id: str, message_id: int, disable_notification: bool = True) -> Dict[str, Any]:
        payload = {
            "chat_id": str(chat_id).strip(),
            "message_id": message_id,
            "disable_notification": disable_notification,
        }
        return self._call("pinChatMessage", payload)

    def set_my_commands(self, commands: List[Dict[str, str]]) -> Dict[str, Any]:
        return self._call("setMyCommands", {"commands": commands})

    def get_updates(
        self, offset: Optional[int] = None, limit: int = 100, timeout: int = 0
    ) -> List[Dict[str, Any]]:
        # timeout > 0 = long polling: o Telegram segura a conexao ate chegar um clique/mensagem
        payload: Dict[str, Any] = {
            "limit": limit,
            "timeout": int(timeout),
            "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            payload["offset"] = offset
        res = self._call("getUpdates", payload, retries=2, http_timeout=int(timeout) + 15)
        if not res.get("ok"):
            return []
        return res.get("result", [])
