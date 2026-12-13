import argparse
import threading
import time
import os
import sys

# Ensure src/ imports work when invoked from repo root
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from approval import build_shortcut_menu_markup, enqueue_and_notify, process_updates, send_shortcut_menu
from collectors import collect_all
from tce_historico import payments_to_items, refresh_history
from report import build_daily_report_junqueiropolis
from storage import load_json, load_state, save_json, trim_seen
from telegram_api import TelegramClient


def main() -> int:
    parser = argparse.ArgumentParser(description="Monitoramento JP — 24h na nuvem, 100% gratuito")
    parser.add_argument("--mode", choices=["full", "callbacks", "daily-report", "menu"], default="full")
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--state", default="state/state.json")
    parser.add_argument(
        "--listen",
        type=int,
        default=0,
        help="Modo Resposta Rapida: segundos escutando o Telegram ao vivo (long polling) apos o ciclo",
    )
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

    # 2) Coletores oficiais rodam em segundo plano enquanto o bot ja escuta o Telegram
    collected: dict = {}
    collector = None
    if args.mode == "full":
        def _run_collectors() -> None:
            try:
                items = collect_all(cfg, state)
                try:  # historico oficial TCE-SP + alerta de pagamento novo no nome de politico
                    items += payments_to_items(refresh_history(cfg, state))
                except Exception as e:
                    print(f"[tce_hist] Erro: {e}")
                collected["items"] = items
            except Exception as e:  # um coletor com erro nunca derruba o robo
                print(f"[collectors] Erro geral: {e}")
                collected["items"] = []

        collector = threading.Thread(target=_run_collectors, daemon=True)
        collector.start()

    def _deliver_collected() -> None:
        new_items = collected.pop("items", None)
        if new_items is None:
            return
        print(f"[collectors] Novos itens encontrados: {len(new_items)}")
        sent_count = enqueue_and_notify(tg, chat_id, state, new_items, max_per_run=max_per_run)
        print(f"[telegram] Itens enviados para fila de aprovacao: {sent_count}")
        trim_seen(state, max_seen=max_seen)
        save_json(args.state, state)

    # 3) Modo Resposta Rapida: escuta cliques e comandos ao vivo (resposta em 1-3 s)
    deadline = time.monotonic() + max(args.listen, 0)
    total = 0
    if args.listen > 0:
        print(f"[listen] Escutando o Telegram ao vivo por {args.listen}s...")
    while args.listen > 0:
        if collector is not None and not collector.is_alive():
            _deliver_collected()
        remaining = int(deadline - time.monotonic())
        if remaining < 5:
            break
        collecting = collector is not None and collector.is_alive()
        try:
            n = process_updates(
                tg, chat_id, owner_id, state,
                publish_chat_id=publish_chat_id, cfg=cfg,
                poll_timeout=3 if collecting else min(25, remaining - 2),
            )
        except Exception as e:  # nunca derruba o robo por um clique com erro
            print(f"[listen] Erro ao processar atualizacao: {e}")
            time.sleep(3)
            continue
        if n:
            total += n
            save_json(args.state, state)
            print(f"[listen] {n} acao(oes) respondida(s) na hora")

    # Garante que a coleta termina e e entregue mesmo sem escuta (ou se demorou muito)
    if collector is not None:
        collector.join(timeout=600)
        _deliver_collected()
    if args.listen > 0:
        print(f"[listen] Fim da escuta. Total respondido: {total}")
    trim_seen(state, max_seen=max_seen)
    save_json(args.state, state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
