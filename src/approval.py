from typing import Any, Dict, List, Optional

from collectors import fmt_dt
from telegram_api import TelegramClient


def build_buttons(item_id: str) -> Dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "✅ Aprovar", "callback_data": f"approve:{item_id}"},
                {"text": "❌ Ignorar", "callback_data": f"ignore:{item_id}"},
                {"text": "✏️ Editar", "callback_data": f"edit:{item_id}"},
            ]
        ]
    }


def format_queue_message(item: Dict[str, Any], status_override: Optional[str] = None) -> str:
    status = status_override or item.get("status", "AGUARDANDO APROVAÇÃO")
    lines = [
        f"{item.get('tag_header', item.get('etiqueta', 'MONITORAMENTO JP'))}",
        f"ID: {item['id']} | Status: {status}",
        "",
        item.get("titulo", ""),
        "",
        item.get("resumo", ""),
        "",
        f"Fonte: {item.get('fonte', 'Não informada')}",
        f"Data do dado: {item.get('data_dado', fmt_dt())}",
    ]
    if item.get("link"):
        lines.append(f"Link oficial: {item['link']}")
    if item.get("aviso"):
        lines.append(f"Observação: {item['aviso']}")
    return "\n".join(lines).strip()


def format_approved_post(item: Dict[str, Any]) -> str:
    lines = [
        f"✅ APROVADO — {item.get('etiqueta', 'MONITORAMENTO JP')}",
        "",
        item.get("titulo", ""),
        "",
        item.get("resumo", ""),
        "",
        f"Fonte: {item.get('fonte', 'Não informada')}",
        f"Data: {item.get('data_dado', fmt_dt())}",
    ]
    if item.get("link"):
        lines.append(f"Link: {item['link']}")
    if item.get("aviso"):
        lines.append(f"Obs.: {item['aviso']}")
    return "\n".join(lines).strip()


def enqueue_and_notify(
    tg: TelegramClient,
    chat_id: str,
    state: Dict[str, Any],
    items: List[Dict[str, Any]],
    max_per_run: int = 8,
) -> int:
    sent = 0
    queue = state.setdefault("queue", {})
    seen = state.setdefault("seen_ids", [])
    hashes = state.setdefault("content_hashes", [])

    # Garante Alerta Civil sempre no topo
    items_sorted = sorted(items, key=lambda x: (int(x.get("priority", 9)), x.get("id", "")))
    for item in items_sorted[:max_per_run]:
        item_id = item["id"]
        if item_id in seen:
            continue
        item["status"] = "AGUARDANDO APROVAÇÃO"
        item["created_at"] = fmt_dt()

        text = format_queue_message(item)
        res = tg.send_message(chat_id, text, reply_markup=build_buttons(item_id))
        if res.get("ok"):
            msg_id = res["result"]["message_id"]
            item["message_id"] = msg_id
            queue[item_id] = item
            seen.append(item_id)
            if item.get("content_hash"):
                hashes.append(item["content_hash"])
            sent += 1
        else:
            print(f"[telegram] Falha ao enviar {item_id}: {res}")
    return sent


def process_updates(
    tg: TelegramClient,
    chat_id: str,
    owner_id: int,
    state: Dict[str, Any],
    publish_chat_id: str = "",
) -> int:
    last_id = int(state.get("last_update_id") or 0)
    offset = last_id + 1 if last_id > 0 else None
    updates = tg.get_updates(offset=offset)
    if not updates:
        return 0

    queue = state.setdefault("queue", {})
    processed = 0

    for upd in updates:
        uid = int(upd.get("update_id", 0))
        if uid > last_id:
            last_id = uid

        # 1) Botões Aprovar / Ignorar / Editar
        cb = upd.get("callback_query")
        if cb:
            cb_id = cb["id"]
            from_id = int(cb.get("from", {}).get("id", 0))
            data = str(cb.get("data", ""))
            msg = cb.get("message") or {}
            msg_id = msg.get("message_id")
            msg_chat_id = str(msg.get("chat", {}).get("id", chat_id))

            if from_id != owner_id:
                tg.answer_callback_query(cb_id, "Apenas o administrador pode aprovar.", show_alert=True)
                continue

            if ":" not in data:
                tg.answer_callback_query(cb_id, "Ação inválida.")
                continue

            action, item_id = data.split(":", 1)
            item = queue.get(item_id)
            if not item:
                tg.answer_callback_query(cb_id, "Item não encontrado na fila.")
                continue

            if action == "approve":
                item["status"] = "APROVADO"
                item["approved_at"] = fmt_dt()
                approved_text = format_approved_post(item)
                if msg_id:
                    tg.edit_message_text(msg_chat_id, msg_id, approved_text, reply_markup={"inline_keyboard": []})
                if publish_chat_id:
                    tg.send_message(publish_chat_id, approved_text)
                tg.answer_callback_query(cb_id, "Aprovado com sucesso!")
                processed += 1

            elif action == "ignore":
                item["status"] = "IGNORADO"
                item["ignored_at"] = fmt_dt()
                if msg_id:
                    ignored_text = format_queue_message(item, status_override="❌ IGNORADO")
                    tg.edit_message_text(msg_chat_id, msg_id, ignored_text, reply_markup={"inline_keyboard": []})
                tg.answer_callback_query(cb_id, "Item ignorado.")
                processed += 1

            elif action == "edit":
                item["status"] = "AGUARDANDO EDIÇÃO"
                tg.answer_callback_query(cb_id, "Envie /editar para alterar o texto.")
                tg.send_message(
                    msg_chat_id,
                    f"✏️ Modo edição ativado para {item_id}.\nEnvie no grupo:\n/editar {item_id} Seu novo texto aqui",
                    reply_to_message_id=msg_id,
                )
                processed += 1

        # 2) Comandos do administrador (/fila e /editar)
        message = upd.get("message")
        if message:
            from_id = int(message.get("from", {}).get("id", 0))
            if from_id != owner_id:
                continue
            text = (message.get("text") or "").strip()
            msg_chat_id = str(message.get("chat", {}).get("id", chat_id))

            if text.startswith("/fila"):
                pending = [
                    it for it in queue.values()
                    if it.get("status") in ("AGUARDANDO APROVAÇÃO", "AGUARDANDO EDIÇÃO")
                ]
                pending.sort(key=lambda x: (int(x.get("priority", 9)), x.get("created_at", "")))
                if not pending:
                    tg.send_message(msg_chat_id, "📋 Fila de aprovação vazia no momento.")
                else:
                    lines = ["📋 FILA DE APROVAÇÃO (Alerta Civil sempre no topo):"]
                    for idx, it in enumerate(pending[:15], 1):
                        lines.append(f"{idx}. [{it['etiqueta']}] {it['titulo'][:80]} (ID: {it['id']})")
                    tg.send_message(msg_chat_id, "\n".join(lines))
                processed += 1

            elif text.startswith("/editar "):
                parts = text.split(" ", 2)
                if len(parts) < 3:
                    tg.send_message(msg_chat_id, "Use: /editar <ID> <novo texto>")
                    continue
                item_id, new_body = parts[1].strip(), parts[2].strip()
                item = queue.get(item_id)
                if not item:
                    tg.send_message(msg_chat_id, f"ID {item_id} não encontrado na fila.")
                    continue
                item["resumo"] = new_body
                item["status"] = "AGUARDANDO APROVAÇÃO"
                updated_text = format_queue_message(item)
                if item.get("message_id"):
                    tg.edit_message_text(
                        msg_chat_id,
                        int(item["message_id"]),
                        updated_text,
                        reply_markup=build_buttons(item_id),
                    )
                else:
                    tg.send_message(msg_chat_id, updated_text, reply_markup=build_buttons(item_id))
                tg.send_message(msg_chat_id, f"✏️ Item {item_id} atualizado e pronto para Aprovar/Ignorar.")
                processed += 1

    state["last_update_id"] = last_id
    return processed
