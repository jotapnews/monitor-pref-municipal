import argparse
import os
import sys

# Ensure src/ imports work when invoked from repo root
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from approval import build_shortcut_menu_markup, enqueue_and_notify, process_updates, send_shortcut_menu
from collectors import collect_all
from report import build_daily_report_junqueiropolis
from storage import load_json, load_state, save_json, trim_seen
from telegram_api import TelegramClient


def main() -> int:
    parser = argparse.ArgumentParser(description="Monitoramento JP — 24h na nuvem, 100% gratuito")
    parser.add_argument("--mode", choices=["full", "callbacks", "daily-report", "menu"], default="full")
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--state", default="state/state.json")
    args = parser.parse_args()

    token = (os.environ.get("TELEGRAM_TOKEN") or "").strip()
    chat_id = (os.environ.get("CHAT_ID") or "").strip()
    if not token or not chat_id:
        print("Erro: TELEGRAM_TOKEN e CHAT_ID precisam estar definidos nas secrets.")
        return 1

    cfg = load_json(args.config)
    state = load_state(args.state)
    owner_id = int(cfg.get("owner_id", 551453458))
    publish_chat_id = str(cfg.get("publish_chat_id") or "").strip()
    max_per_run = int(cfg.get("limites", {}).get("max_itens_por_execucao", 8))
    max_seen = int(cfg.get("limites", {}).get("max_seen_ids", 2000))

    tg = TelegramClient(token)

    if args.mode == "menu":
        res = send_shortcut_menu(tg, chat_id, try_pin=True)
        print(f"[menu] Enviado: ok={res.get('ok')}")
        return 0 if res.get("ok") else 1

    if args.mode == "daily-report":
        report_text = build_daily_report_junqueiropolis(cfg, state)
        res = tg.send_message(chat_id, report_text, reply_markup=build_shortcut_menu_markup())
        print(f"[daily-report] Enviado com botoes de atalho: ok={res.get('ok')}")
        return 0 if res.get("ok") else 1

    # 1) Sempre processa aprovações, recusas, edições, /fila e /relatorio primeiro
    cb_count = process_updates(tg, chat_id, owner_id, state, publish_chat_id=publish_chat_id, cfg=cfg)
    print(f"[approval] Atualizações processadas: {cb_count}")

    # 2) No modo full, executa os coletores oficiais
    if args.mode == "full":
        new_items = collect_all(cfg, state)
        print(f"[collectors] Novos itens encontrados: {len(new_items)}")
        sent_count = enqueue_and_notify(tg, chat_id, state, new_items, max_per_run=max_per_run)
        print(f"[telegram] Itens enviados para fila de aprovação: {sent_count}")

    trim_seen(state, max_seen=max_seen)
    save_json(args.state, state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
