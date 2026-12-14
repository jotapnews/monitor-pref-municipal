import argparse
from datetime import timedelta
import threading
import time
import os
import sys

# Ensure src/ imports work when invoked from repo root
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from approval import build_shortcut_menu_markup, enqueue_and_notify, process_updates, send_shortcut_menu
from collectors import collect_all, now_sp
from tce_historico import payments_to_items, refresh_history
from report import build_daily_report_junqueiropolis
from storage import load_json, load_state, save_json, trim_seen
from telegram_api import TelegramClient


TCE_KEYS = ("tce_hist", "tce_hist_pausa_ate")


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
    # Historico TCE-SP fica num arquivo separado (state/tce_hist.json)
    tce_path = os.path.join(os.path.dirname(args.state) or ".", "tce_hist.json")
    if os.path.exists(tce_path):
        try:
            state.update(load_json(tce_path))
        except Exception as e:
            print(f"[tce_hist] Nao li {tce_path}: {e}")
    owner_id = int(cfg.get("owner_id", 551453458))
    publish_chat_id = str(cfg.get("publish_chat_id") or "").strip()
    max_per_run = int(cfg.get("limites", {}).get("max_itens_por_execucao", 8))
    max_seen = int(cfg.get("limites", {}).get("max_seen_ids", 2000))

    tg = TelegramClient(token)
    import approval as _ap
    _ap.MODO_APROVACAO = bool(cfg.get("modo_aprovacao", False))
    _ap.STATE_REF = state  # para registrar os audios enviados (pergunta das 20h sobre apagar)
    _ap.STATE_REF["audios_enviados"] = [a for a in state.get("audios_enviados", [])
                                        if a.get("em", "") >= (now_sp() - timedelta(days=3)).strftime("%Y-%m-%d")]
    try:  # limpa da fila posts antigos do Instagram que entraram por engano (nada antigo nos resumos)
        from collectors import describe_event_date as _ded
        q = state.get("queue", {})
        for _k in [k for k, it in q.items() if str(it.get("id", "")).startswith("ig_")
                   and (_ded(str(it.get("data_dado", ""))[:10]).get("days_ago") or 0) > 7]:
            q.pop(_k, None)
    except Exception as e:
        print(f"[limpeza] {e}")
    if not _ap.MODO_APROVACAO:  # sem aprovacao: o que estava "pendente" vira automatico (sai das contagens)
        for _it in state.get("queue", {}).values():
            if _it.get("status") in ("AGUARDANDO APROVAÇÃO", "AGUARDANDO EDIÇÃO"):
                _it["status"] = "AUTOMÁTICO"

    if args.mode == "menu":
        res = send_shortcut_menu(tg, chat_id, try_pin=True)
        print(f"[menu] Enviado: ok={res.get('ok')}")
        return 0 if res.get("ok") else 1

    if args.mode == "daily-report":
        report_text = build_daily_report_junqueiropolis(cfg, state)
        res = tg.send_message(chat_id, report_text, reply_markup=build_shortcut_menu_markup())
        print(f"[daily-report] Enviado com botoes de atalho: ok={res.get('ok')}")
        try:  # boletim em audio (voz Antonio) logo depois do relatorio
            from approval import enviar_boletim

            ok_audio = enviar_boletim(tg, chat_id, state, cfg=cfg)
            print(f"[daily-report] Boletim em audio: ok={ok_audio}")
        except Exception as e:
            print(f"[daily-report] Audio falhou (relatorio ja foi enviado): {e}")
        return 0 if res.get("ok") else 1

    # 0) Painel de atalhos novo (uma vez por versao): aparece sozinho e tenta fixar no topo
    PAINEL_VERSAO = 5  # v5 = nomes dentro de 👤 Vereadores
    if args.mode in ("full", "callbacks") and int(state.get("painel_versao") or 0) < PAINEL_VERSAO:
        res_menu = send_shortcut_menu(tg, chat_id, try_pin=True)
        if res_menu.get("ok"):
            state["painel_versao"] = PAINEL_VERSAO
            save_json(args.state, {k: v for k, v in state.items() if k not in TCE_KEYS})
        print(f"[menu] Painel novo enviado: ok={res_menu.get('ok')}")

    # 1) Sempre processa aprovações, recusas, edições, /fila e /relatorio primeiro
    tg.menu_markup = build_shortcut_menu_markup()  # menu sempre por ultimo (apaga o anterior)
    tg.menu_ids = {str(k): v for k, v in (state.get("menu_ids") or {}).items()}
    cb_count = process_updates(tg, chat_id, owner_id, state, publish_chat_id=publish_chat_id, cfg=cfg)
    print(f"[approval] Atualizações processadas: {cb_count}")

    # 2) Coletores oficiais rodam em segundo plano enquanto o bot ja escuta o Telegram
    collected: dict = {}
    collector = None
    def _run_collectors() -> None:
        try:
            collected["items"] = collect_all(cfg, state)
        except Exception as e:  # um coletor com erro nunca derruba o robo
            print(f"[collectors] Erro geral: {e}")
            collected["items"] = []
        try:  # dinheiro federal (Portal da Transparencia) - fase 1: so registra em state/emendas.json
            from emendas import coletar as coletar_emendas
            from emendas import gerar_cards as cards_federais
            banco_fed = coletar_emendas(os.path.join(os.path.dirname(args.state), "emendas.json"), now_sp())
            fed = cards_federais(banco_fed, state) if banco_fed else []
            if fed:
                collected["fed_items"] = fed
        except Exception as e:
            print(f"[emendas] Erro: {e}")
        try:  # historico oficial TCE-SP (separado: se o TCE travar, os itens acima ja foram entregues)
            # trabalha numa copia: o estado principal so e alterado pela linha principal
            work = {k: state.get(k) for k in ("tce_hist", "tce_hist_pausa_ate") if k in state}
            work["tce_hist"] = dict(work.get("tce_hist") or {})
            tce_items = payments_to_items(refresh_history(cfg, work, max_fetch=8))
            collected["tce_state"] = work
            if tce_items:
                collected["tce_items"] = tce_items
        except Exception as e:
            print(f"[tce_hist] Erro: {e}")


    from approval import varredura_liberada

    def _talvez_varrer():
        """Varre se estiver no horario (dia util 06-22h / fim de semana 5x) ou se alguem tocou em Atualizar agora."""
        if args.mode != "full":
            return collector
        if collector is not None and collector.is_alive():
            state.pop("varredura_forcada", None)  # ja esta procurando agora
            return collector
        if collector is not None and not state.get("varredura_forcada"):
            return collector  # uma varredura por ciclo, a nao ser que peçam
        forcada = bool(state.pop("varredura_forcada", False))
        if not (forcada or (collector is None and varredura_liberada(cfg, state))):
            return collector
        if collector is not None:
            _deliver_collected()
        state["ultima_varredura"] = now_sp().strftime("%Y-%m-%d %H:%M")
        print(f"[varredura] Iniciando ({'pedida no grupo' if forcada else 'horario normal'})")
        t = threading.Thread(target=_run_collectors, daemon=True)
        t.start()
        return t

    def _save() -> None:
        for _ in range(5):  # a coleta em segundo plano pode estar mexendo no estado
            try:
                save_json(args.state, {k: v for k, v in state.items() if k not in TCE_KEYS})
                tce_part = {k: state[k] for k in TCE_KEYS if k in state}
                if tce_part:
                    save_json(tce_path, tce_part)
                return
            except RuntimeError:
                time.sleep(0.5)
        print("[state] Nao consegui salvar agora; salvo no fim do ciclo")

    def _deliver_collected() -> None:
        tce_state = collected.pop("tce_state", None)
        if tce_state is not None:
            state.update(tce_state)
            _save()
        for extra_key in ("items", "tce_items", "fed_items"):
            _deliver_key(extra_key)

    def _so_recentes(itens: list) -> list:
        """Nada antigo no grupo: item com data mais velha que N dias (padrao 7) e descartado."""
        from collectors import describe_event_date
        max_dias = int(cfg.get("max_dias_item", 7))
        ok = []
        for it in itens:
            if str(it.get("id", "")).startswith("covnot_"):  # COVID na imprensa: tem o proprio limite (30 dias na 1a vez)
                ok.append(it)
                continue
            info = describe_event_date(str(it.get("data_dado", ""))[:10])
            if info.get("parsed") and info.get("days_ago", 0) > max_dias:
                print(f"[recentes] descartado (antigo, {info.get('days_ago')} dias): {str(it.get('titulo', ''))[:70]}")
                state.setdefault("seen_ids", []).append(it.get("id"))
                continue
            ok.append(it)
        return ok

    def _deliver_key(key: str) -> None:
        new_items = collected.pop(key, None)
        if new_items is None:
            return
        print(f"[collectors] Novos itens encontrados: {len(new_items)}")
        new_items = _so_recentes(new_items)
        sent_count = enqueue_and_notify(tg, chat_id, state, new_items, max_per_run=max_per_run)
        print(f"[telegram] Itens enviados ao grupo: {sent_count}")
        if key == "items" and cfg.get("aviso_varredura", True):
            try:  # aviso curto "nada novo / X novidades — proxima varredura em ~8 min"
                from approval import atualizar_aviso_varredura
                atualizar_aviso_varredura(tg, chat_id, state, sent_count, cfg=cfg)
            except Exception as e:
                print(f"[aviso] {e}")
        trim_seen(state, max_seen=max_seen)
        _save()

    # 3) Modo Resposta Rapida: escuta cliques e comandos ao vivo (resposta em 1-3 s)
    deadline = time.monotonic() + max(args.listen, 0)
    total = 0
    if args.listen > 0:
        print(f"[listen] Escutando o Telegram ao vivo por {args.listen}s...")
    def _agenda() -> None:
        try:  # 🌦️ passou o horario da previsao de chuva: pergunta "choveu?" (placar de quem acerta)
            from tempo import verificar as verificar_tempo, rodar as rodar_tempo
            mudou = verificar_tempo(tg, chat_id, state, now_sp())
            if args.mode == "full" and 6 <= now_sp().hour < 22:  # tempo: todo dia, das 6h as 22h
                mudou = rodar_tempo(tg, chat_id, cfg, state, now_sp()) or mudou
            if mudou:
                _save()
        except Exception as e:
            print(f"[tempo] conferencia: {e}")
        try:  # resumos automaticos 08:45 / 15:00 / 20:00
            from approval import enviar_resumos_agendados
            feitos = enviar_resumos_agendados(tg, chat_id, state, cfg)
            if feitos:
                print(f"[agenda] Resumo(s) automatico(s) enviado(s): {feitos}")
                _save()
        except Exception as e:
            print(f"[agenda] {e}")

    if args.mode == "full":
        _agenda()
    collector = _talvez_varrer()
    if args.mode == "full" and collector is None:
        print("[varredura] Fora do horario de varredura: so escutando o grupo (🔄 Atualizar agora forca)")
    while args.listen > 0:
        if args.mode == "full":
            _agenda()
            collector = _talvez_varrer()
        if collector is not None:
            _deliver_collected()  # entrega o que ja ficou pronto, sem esperar o resto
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
            print(f"[listen] {n} acao(oes) respondida(s) na hora")
        if tg._precisa_menu:  # menu sempre por ultimo: apaga o anterior e manda um so
            tg.fechar_menu()
            state["menu_ids"] = dict(tg.menu_ids)
            _save()
        elif n:
            _save()

    # Garante que a coleta termina e e entregue mesmo sem escuta (ou se demorou muito)
    if collector is not None:
        collector.join(timeout=600)
        _deliver_collected()
    if args.listen > 0:
        print(f"[listen] Fim da escuta. Total respondido: {total}")
    tg.fechar_menu()
    state["menu_ids"] = dict(tg.menu_ids)
    trim_seen(state, max_seen=max_seen)
    _save()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
