import html
from datetime import timedelta
import re
from typing import Tuple, Any, Dict, List, Optional

from collectors import describe_event_date, fmt_dt, now_sp
from dossier import build_dossier, extract_natural_query
from report import build_daily_report_junqueiropolis
from telegram_api import TelegramClient


STATE_REF: Dict[str, Any] = {}  # estado do bot (main define): registra os audios enviados p/ apagar depois


def _registrar_audio(res: Dict[str, Any], chat_id: str) -> None:
    from collectors import now_sp
    if not res.get("ok"):
        return
    lst = STATE_REF.setdefault("audios_enviados", []) if STATE_REF is not None else []
    lst.append({"id": res["result"]["message_id"], "chat": str(chat_id), "em": now_sp().strftime("%Y-%m-%d %H:%M")})
    del lst[:-400]


def enviar_audio(tg: TelegramClient, chat_id: str, texto_html: str, legenda: str = "",
                 reply_to: Optional[int] = None, markup: Optional[Dict[str, Any]] = None) -> bool:
    """Gera a voz (Antonio) do texto e manda como mensagem de voz. Avisa se nao conseguir."""
    from audio import gerar_audio

    caminho = gerar_audio(texto_html)
    if not caminho:
        tg.send_message(chat_id, "🔇 Não consegui gerar o áudio agora. Tente de novo em alguns minutos.",
                        reply_to_message_id=reply_to)
        return False
    try:
        res = tg.send_voice(chat_id, caminho, caption=legenda, reply_to_message_id=reply_to, reply_markup=markup)
        _registrar_audio(res, chat_id)
    finally:
        try:
            import os
            os.remove(caminho)
        except Exception:
            pass
    return bool(res.get("ok"))

BRL_RE = re.compile(r"(~?R\$\s*[\d\.]+,\d{2}(?:/(?:mês|dia))?)")
HIGHLIGHT_LABEL_RE = re.compile(
    r"(👤\s*(?:Vereador\(es\) em destaque|Em destaque na notícia|Nomes citados no PDF):\s*)(.+)"
)
RANK_LINE_RE = re.compile(r"^(\d+\.\s+)([^:]+)(:\s*)(.+)$")


def _esc(text: str) -> str:
    return html.escape(str(text or ""), quote=False)


def _limpa(text: str) -> str:
    """Tira marcacoes (<b>, <i>, <a ...>) de textos que vieram prontos: nada de '<b>' aparecendo no grupo."""
    t = re.sub(r"</?(?:b|i|u|s|code|pre|strong|em)>", "", str(text or ""))
    return re.sub(r'<a\s+href="[^"]*">(.*?)</a>', r"\1", t)


def cor_do_item(item: Dict[str, Any]) -> str:
    """🔴 perigo · 🟠 alerta/investigar · 🟡 atencao · 🟢 noticia boa · ⚪ informativo (+ icone de tempo)."""
    iid = str(item.get("id", ""))
    txt = f"{item.get('etiqueta', '')} {item.get('titulo', '')}".lower()
    if iid.startswith("conc_") or "concurso" in txt or "edital" in txt and "pncp" not in iid:
        return "📢⚠️"
    if iid.startswith("ac_") or re.search(r"óbito|obito|morre|morte|tempestade|granizo|vendaval", txt):
        return "🔴⛈️" if re.search(r"tempestade|granizo|chuva|vendaval", txt) else "🔴"
    if re.search(r"chuva|tempo —|vento", txt):
        return "🔴⛈️" if str(item.get("priority")) == "1" else "🟡🌦️"
    if iid.startswith("alr_") or "investigar" in txt or "punida" in txt:
        return "🟠"
    if re.search(r"vacina", txt) or iid.startswith(("fed_", "cv_")):
        return "🟢"
    if re.search(r"covid|saúde|saude|surto|dengue|aviso do bot", txt):
        return "🟡"
    return "⚪"


def _bold_names_and_values(raw_text: str) -> str:
    """Escapa HTML com segurança e coloca nomes em destaque e valores em R$ em negrito."""
    out_lines: List[str] = []
    for line in _limpa(raw_text).splitlines():
        esc_line = _esc(line)
        # 1) Linha de ranking: "1. Nome do Vereador: R$ ..." -> nome em negrito
        rm = RANK_LINE_RE.match(esc_line)
        if rm:
            esc_line = f"{rm.group(1)}<b>{rm.group(2)}</b>{rm.group(3)}{rm.group(4)}"
        else:
            # 2) Linha com "👤 Vereador(es) em destaque: ..." -> nomes em negrito
            hm = HIGHLIGHT_LABEL_RE.match(esc_line)
            if hm:
                esc_line = f"{hm.group(1)}<b>{hm.group(2)}</b>"

        # 3) Qualquer valor em R$ (incluindo /mês e /dia) em negrito
        esc_line = BRL_RE.sub(r"<b>\1</b>", esc_line)
        out_lines.append(esc_line)
    return "\n".join(out_lines)


def item_links(item: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    """(link para abrir, link para baixar o PDF) — so URLs oficiais ja presentes no item."""
    if not item:
        return "", ""
    link = str(item.get("link") or "").strip().replace("tce.sp.gov.br/municipios/", "tce.sp.gov.br/municipio/")
    pdf = str(item.get("pdf") or "").strip()
    if not pdf and ("/download/" in link or link.lower().endswith(".pdf")):
        pdf = link
    from urllib.parse import quote

    def _clean(u: str) -> str:
        if not u.startswith(("http://", "https://")):
            return ""
        return quote(u, safe=":/?&=#%+,;@!~*'()$-._")

    return _clean(link), _clean(pdf)


def build_resumos_markup() -> Dict[str, Any]:
    """Menu de resumos: escolhe o ASSUNTO; depois o bot pergunta o PERIODO."""
    pessoas = [("Neto (Prefeito)", "neto"), ("Daniel (Vice)", "daniel"), ("Batata", "batata"), ("Renato", "renato"),
               ("Anderson", "anderson"), ("Bruno", "bruno"), ("Edvaldo", "edvaldo"), ("Elizeu", "elizeu"),
               ("Samir", "samir"), ("Adriano", "adriano"), ("Teresinha", "teresinha")]
    rows = [
        [{"text": "📰 Geral", "callback_data": "res:geral"}, {"text": "🗺️ Região (Alta Paulista)", "callback_data": "res:regiao"}],
        [{"text": "🟢 Só Junqueirópolis", "callback_data": "res:junqueiropolis"},
         {"text": "🔵 Só Dracena", "callback_data": "res:dracena"}],
        [{"text": "🏛️ Vereadores (atos/viagens)", "callback_data": "res:vereadores"},
         {"text": "🗞️ Imprensa regional", "callback_data": "res:imprensa"}],
    ]
    linha: List[Dict[str, str]] = []
    for rotulo, chave in pessoas:
        linha.append({"text": f"👤 {rotulo}", "callback_data": f"res:{chave}"})
        if len(linha) == 3:
            rows.append(linha)
            linha = []
    if linha:
        rows.append(linha)
    return {"inline_keyboard": rows}


def build_periodo_markup(filtro: str) -> Dict[str, Any]:
    return {"inline_keyboard": [
        [{"text": "⏱️ Última 1 hora", "callback_data": f"res:{filtro}:1"},
         {"text": "🕐 Últimas 24 horas", "callback_data": f"res:{filtro}:24"}],
        [{"text": "📅 Últimos 7 dias", "callback_data": f"res:{filtro}:168"},
         {"text": "🗓️ Últimos 30 dias", "callback_data": f"res:{filtro}:720"}],
    ]}


def _horas_do_texto(texto: str, padrao_dias: int) -> int:
    """'1h' '3 horas' '24h' '7d' '7 dias' '30' -> horas."""
    t = texto.lower()
    m = re.search(r"(\d{1,3})\s*(h|hora|horas)\b", t)
    if m:
        return max(1, min(int(m.group(1)), 72))
    m = re.search(r"(\d{1,3})\s*(d|dia|dias)?\b", t)
    if m:
        return 24 * max(1, min(int(m.group(1)), 60))
    return 24 * padrao_dias


def nome_ouvinte(cfg: Optional[Dict[str, Any]], user_id: int) -> str:
    """Jeff para o numero do dono; qualquer outro numero: Maira (config: usuarios / nome_outros_usuarios)."""
    cfg = cfg or {}
    return (cfg.get("usuarios", {}) or {}).get(str(user_id)) or cfg.get("nome_outros_usuarios", "Maíra")


_ALERTA_RE = re.compile(r"morte|morre|óbito|obito|alerta|tempestade|granizo|chuva forte|vendaval|surto|epidemia|"
                        r"concurso|processo seletivo|edital|vagas?\b|inscri[çc]|oportunidade|investigar|punida", re.I)
_NUM_RE = re.compile(r"(R\$\s*[\d\.]+(?:,\d{2})?(?:\s*(?:mil|milh[õo]es))?|\b\d+(?:[\.,]\d+)*\s*(?:mm|%|casos?|"
                     r"óbitos?|mortes?|vagas?|dias|leitos?|pessoas|fam[íi]lias)\b)")


def formatar_boletim(linhas: List[str]) -> str:
    """Boletim escrito: cabecalhos em negrito, noticias numeradas (1, 2, 3...) com espaco entre elas,
    alertas/oportunidades inteiros em negrito e numeros/valores em negrito."""
    out: List[str] = []
    n = 0
    for i, ln in enumerate(linhas):
        t = _limpa(ln).strip()
        if not t:
            continue
        ultima = i == len(linhas) - 1
        if i == 0 or ultima or t.startswith(("Fala,", "Até mais", "Resumindo")):
            out.append(("\n" if ultima else "") + f"<b>{_esc(t)}</b>" if i == 0 else ("\n" if ultima else "") + _esc(t))
            continue
        if t.isupper() and len(t) < 40:  # cidade: JUNQUEIRÓPOLIS / DRACENA / REGIÃO
            out.append(f"\n🏙️ <b>{_esc(t)}</b>")
            n = 0
            continue
        if t.endswith(":"):  # grupo: "Prefeitura, Diário Oficial:"
            out.append(f"\n<b>{_esc(t)}</b>")
            continue
        if t.startswith("Nada novo"):
            out.append(_esc(t))
            continue
        n += 1
        corpo = _NUM_RE.sub(lambda m: f"<b>{m.group(1)}</b>" if re.search(r"\d", m.group(1)) else m.group(1), _esc(t))
        if _ALERTA_RE.search(t):
            corpo = "⚠️ <b>" + re.sub(r"</?b>", "", corpo) + "</b>"
        out.append(f"{n}. {corpo}\n")
    return "\n".join(out).replace("\n\n\n", "\n\n").strip()


def enviar_boletim(tg: TelegramClient, chat_id: str, state: Dict[str, Any], horas: int = 24,
                   filtro: str = "geral", cfg: Optional[Dict[str, Any]] = None, ouvinte: str = "",
                   so_novos: bool = False) -> bool:
    """Boletim informativo: primeiro POR ESCRITO, depois em AUDIO (voz Antonio) com o mesmo conteudo."""
    from audio import montar_boletim
    from collectors import now_sp

    texto = montar_boletim(state, now_sp(), horas=horas, filtro=filtro, cfg=cfg, so_novos=so_novos,
                           ouvinte=ouvinte or (cfg or {}).get("ouvintes_boletim_automatico", "Jeff e Maíra"))
    linhas = texto.split("\n")
    html_txt = formatar_boletim(linhas)
    corpo = [ln.strip() for ln in linhas[1:-1] if ln.strip()]
    vazio = all(ln.startswith("Nada novo") or ln in ("JUNQUEIRÓPOLIS", "DRACENA", "REGIÃO") for ln in corpo)
    if vazio:  # nada para contar: so o texto, sem audio
        tg.send_message(chat_id, "📰 " + html_txt, reply_markup=build_shortcut_menu_markup())
        return False
    tg.send_message(chat_id, "📰 " + html_txt)
    return enviar_audio(tg, chat_id, texto, legenda="🔊 <b>Boletim em áudio</b> — mesmo conteúdo do texto acima",
                        markup=build_shortcut_menu_markup())


def perguntar_apagar_audios(tg: TelegramClient, chat_id: str, state: Dict[str, Any], agora: Any) -> bool:
    """20h: pergunta se apaga os audios de ONTEM (Telegram so deixa apagar ate 48 h)."""
    ontem = (agora - timedelta(days=1)).strftime("%Y-%m-%d")
    alvo = [a for a in state.get("audios_enviados", []) if a.get("em", "").startswith(ontem)]
    if not alvo:
        return False
    dia = (agora - timedelta(days=1)).strftime("%d/%m")
    tg.send_message(
        chat_id,
        f"🗑️ Apagar os <b>{len(alvo)} áudio(s) de ontem</b> (dia {dia})? Os textos continuam no grupo.\n"
        "<i>Depois de 48 h o Telegram não deixa mais apagar.</i>",
        reply_markup={"inline_keyboard": [[{"text": "🗑️ Sim, apagar", "callback_data": f"apagar:sim:{ontem}"},
                                           {"text": "Não", "callback_data": f"apagar:nao:{ontem}"}]]})
    return True


def enviar_resumos_agendados(tg: TelegramClient, chat_id: str, state: Dict[str, Any],
                             cfg: Optional[Dict[str, Any]] = None, agora: Optional[Any] = None) -> List[str]:
    """Resumos automaticos (sem pedir): 08:45, 15:00 e 20:00 (config resumos_automaticos).
    Envia uma vez por dia em cada horario; se o bot estava parado, manda ate 3 h depois do horario."""
    from collectors import now_sp

    cfg = cfg or {}
    agora = agora or now_sp()
    hoje = agora.strftime("%Y-%m-%d")
    feitos = state.setdefault("resumos_enviados", {})
    enviados: List[str] = []
    for slot in cfg.get("resumos_automaticos", []):
        hh, mm = (int(x) for x in slot.get("hora", "20:00").split(":"))
        alvo = agora.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if not (alvo <= agora <= alvo + timedelta(hours=3)):
            continue
        if feitos.get(slot["nome"]) == hoje:
            continue
        feitos[slot["nome"]] = hoje  # marca antes de enviar: nunca duplica se algo falhar no meio
        try:
            if slot.get("com_relatorio"):
                tg.send_message(chat_id, build_daily_report_junqueiropolis(cfg, state),
                                reply_markup=build_shortcut_menu_markup())
            tg.send_message(chat_id, f"🗞️ <b>{_esc(slot.get('titulo', 'Resumo'))}</b> — {agora:%d/%m %H:%M}")
            enviar_boletim(tg, chat_id, state, horas=int(slot.get("horas_janela", 24)), filtro="geral", cfg=cfg, so_novos=True,
                           ouvinte=cfg.get("ouvintes_boletim_automatico", "Jeff e Maíra"))
            if slot.get("com_relatorio"):
                perguntar_apagar_audios(tg, chat_id, state, agora)
            enviados.append(slot["nome"])
        except Exception as e:
            print(f"[agenda] Erro no resumo {slot['nome']}: {e}")
    return enviados


def link_buttons_row(item: Optional[Dict[str, Any]]) -> List[Dict[str, str]]:
    link, pdf = item_links(item)
    row: List[Dict[str, str]] = []
    if link and link != pdf:
        row.append({"text": "📸 Ver post" if "instagram.com" in link else "🔗 Abrir no site oficial", "url": link})
    if pdf:
        row.append({"text": "📥 Baixar PDF", "url": pdf})
    return row


MODO_APROVACAO = False  # definido pelo config.json ("modo_aprovacao"); False = tudo automatico


def build_buttons(item_id: str, item: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    rows: List[List[Dict[str, str]]] = []
    if MODO_APROVACAO:
        rows.append([
            {"text": "✅ Aprovar", "callback_data": f"approve:{item_id}"},
            {"text": "❌ Ignorar", "callback_data": f"ignore:{item_id}"},
            {"text": "✏️ Editar", "callback_data": f"edit:{item_id}"},
        ])
    eh_alerta = str(item_id).startswith("alr_")
    rows.append([{"text": "🔊 Ouvir", "callback_data": f"ouvir:{item_id}"},
                 {"text": "🗂️ Pauta p/ apurar" if eh_alerta else "📲 Post pronto", "callback_data": f"post:{item_id}"}])
    links = link_buttons_row(item)
    if links:
        rows.append(links)
    return {"inline_keyboard": rows}


def build_shortcut_menu_markup() -> Dict[str, Any]:
    """Painel de botões de atalho fixável no topo do grupo e exibido no relatório diário."""
    return {
        "inline_keyboard": [
            [
                {"text": "📊 Relatório Hoje", "callback_data": "menu:relatorio"},
                {"text": "📋 Ver Fila", "callback_data": "menu:fila"},
            ],
            [{"text": "🔄 Atualizar agora", "callback_data": "menu:atualizar"}],
            [
                {"text": "🔊 Boletim em áudio", "callback_data": "menu:audio"},
                {"text": "📰 Resumos por assunto", "callback_data": "menu:resumos"},
            ],
            [
                {"text": "💰 Gastos Prefeito", "callback_data": "menu:gastos"},
                {"text": "🏛️ Neto Furini", "callback_data": "menu:neto"},
            ],
            [
                {"text": "👤 Vereadores", "callback_data": "menu:vereadores"},
                {"text": "🔵 Dracena", "callback_data": "menu:dracena"},
            ],
        ]
    }


def build_vereadores_markup() -> Dict[str, Any]:
    """Dentro de 👤 Vereadores: cada um, varredura de todos e o Sherlock investigando."""
    nomes = [("Batata", "batata"), ("Renato", "renato"), ("Anderson", "anderson"), ("Bruno", "bruno"),
             ("Edvaldo", "edvaldo"), ("Elizeu", "elizeu"), ("Samir", "samir"), ("Adriano", "adriano"),
             ("Teresinha", "teresinha")]
    linhas = [[{"text": n, "callback_data": f"menu:{k}"} for n, k in nomes[i:i + 3]] for i in range(0, len(nomes), 3)]
    return {"inline_keyboard": [[{"text": "📋 Varredura de todos", "callback_data": "menu:todosvereadores"},
                                 {"text": "🕵️ Sherlock investiga", "callback_data": "menu:sherlockver"}]]
            + linhas + [[{"text": "⬅️ Voltar ao painel", "callback_data": "menu:painel"}]]}


def send_shortcut_menu(tg: TelegramClient, chat_id: str, try_pin: bool = True) -> Dict[str, Any]:
    text = (
        "<b>📌 PAINEL DE ATALHOS — MONITORAMENTO JP</b>\n\n"
        "Toque em qualquer botão abaixo para receber o resumo pronto (com nomes e valores em <b>negrito</b> e links oficiais):\n"
        "• <b>Relatório Hoje / Fila</b>\n"
        "• <b>🔊 Boletim em áudio</b> (voz lendo o que chegou nas últimas 24h)\n"
        "• <b>Gastos do Prefeito (TCE-SP) / Neto Furini</b>\n"
        "• <b>Vereadores / Dracena / Capivara individual</b>\n\n"
        "<i>Dica: fixe esta mensagem no topo do grupo para usar sempre que quiser (ou digite /menu).</i>"
    )
    tg._mandando_menu = True  # o painel FIXADO e o proprio menu: nao e filtrado
    try:
        res = tg.send_message(chat_id, text, reply_markup=build_shortcut_menu_markup())
    finally:
        tg._mandando_menu = False
    if try_pin and res.get("ok"):
        msg_id = res["result"]["message_id"]
        tg.pin_chat_message(chat_id, msg_id, disable_notification=True)
    # Registra também os comandos no menu "/" do Telegram
    tg.set_my_commands([
        {"command": "menu", "description": "Abrir painel de botões de atalho"},
        {"command": "boletim", "description": "Boletim (texto + áudio) das últimas 24 horas"},
        {"command": "resumo", "description": "Resumo: /resumo regiao 1h | 24h | 7d | 30d, /resumo anderson 30d"},
        {"command": "relatorio", "description": "Relatório diário completo de Junqueirópolis"},
        {"command": "fila", "description": "Ver fila de aprovação (Alerta Civil no topo)"},
        {"command": "buscar", "description": "Capivara/dossiê de qualquer nome ou empresa"},
        {"command": "capivara", "description": "Puxar capivara de político ou assunto"},
    ])
    return res


def _format_date_line(data_dado: str) -> str:
    dinfo = describe_event_date(data_dado)
    if dinfo.get("parsed"):
        extra = f" ({dinfo['weekday']} — {'vai acontecer' if dinfo.get('days_ago', 0) < 0 else 'aconteceu'} {dinfo['ago']})"
        if dinfo.get("is_weekend"):
            extra += " ⚠️ FINAL DE SEMANA"
        return f"{_esc(data_dado)}{_esc(extra)}"
    return _esc(data_dado or fmt_dt())


def format_queue_message(item: Dict[str, Any], status_override: Optional[str] = None) -> str:
    status = status_override or item.get("status", "AGUARDANDO APROVAÇÃO")
    header = _esc(_limpa(item.get("tag_header", item.get("etiqueta", "MONITORAMENTO JP"))))
    titulo = _bold_names_and_values(item.get("titulo", ""))
    resumo = _bold_names_and_values(item.get("resumo", ""))
    posted_at = item.get("created_at") or fmt_dt()

    lines = [
        f"{cor_do_item(item)} <b>{header}</b>",
        *([f"ID: <code>{_esc(item['id'])}</code> | Status: <b>{_esc(status)}</b>", ""] if MODO_APROVACAO else [""]),
        f"<b>{titulo}</b>" if "<b>" not in titulo else titulo,
        "",
        resumo,
        "",
        f"<b>Fonte:</b> {_esc(item.get('fonte', 'Não informada'))}",
        f"<b>📅 {'Publicado no Instagram em' if str(item.get('id', '')).startswith('ig_') else 'Publicado oficialmente em'}:</b> {_format_date_line(item.get('data_dado', '')) if item.get('data_dado') else 'data não informada pela fonte'}",
        f"<i>🤖 Atualizado no grupo em: {_esc(posted_at)}</i>",
    ]
    if item.get("link"):
        lines.append(f"<b>Link oficial:</b> {_esc(item['link'])}")
    _lk, _pdf = item_links(item)
    if _pdf and _pdf != item.get("link"):
        lines.append(f"<b>📥 Baixar PDF oficial:</b> {_esc(_pdf)}")
    if item.get("aviso"):
        lines.append(f"<i>Observação: {_esc(item['aviso'])}</i>")
    return "\n".join(lines).strip()


_TECNICAS = re.compile(r"^(ℹ️|⚠️ Não é|⚠️ Isso NÃO|Observação|Fonte:|Link oficial|📥|🤖|ID:)", re.I)


def _quando_curto(data_dado: str) -> str:
    from collectors import describe_event_date
    info = describe_event_date(str(data_dado or "")[:10])
    if not info.get("parsed"):
        return str(data_dado or "")[:16]
    hora = re.search(r"(\d{1,2})[h:](\d{2})", str(data_dado)[10:])
    h = f" às {int(hora.group(1))}h{hora.group(2)}" if hora else ""
    d = info.get("days_ago", 99)
    dia = "Hoje" if d == 0 else "Ontem" if d == 1 else ("Amanhã" if d == -1 else info["date_fmt"][:5])
    return dia + h


def format_card_pro(item: Dict[str, Any]) -> str:
    """Card no padrao 'canal de noticias': cor + categoria/cidade, TITULO forte, 2-4 linhas do que importa,
    rodape curto (quando + fonte). Sem rodape tecnico."""
    etq = _limpa(item.get("etiqueta", "")).strip()
    etq = re.sub(r"^[^\wÀ-ú]+", "", etq)  # tira emojis do inicio
    onde = " ".join(str(item.get(k, "")) for k in ("tag_header", "etiqueta", "fonte", "titulo")).upper()
    cidade = "Junqueirópolis" if "JUNQ" in onde else ("Dracena" if "DRACENA" in onde else "")
    cat = re.sub(r"\s*[—-]?\s*\b(JUNQUEIRÓPOLIS|JUNQUEIROPOLIS|JUNQ|DRACENA)\b.*$", "", etq, flags=re.I).strip(" —-")
    topo = f"{cor_do_item(item)} <b>{_esc(cat.upper()[:40])}</b>" + (f" · {cidade}" if cidade else "")
    linhas = []
    for ln in _limpa(item.get("resumo", "")).splitlines():
        t = ln.strip()
        if not t or _TECNICAS.match(t):
            continue
        linhas.append(t)
    if str(item.get("id", "")).startswith("do_") and any(t.startswith("• R$") for t in linhas):
        # Diario: o DINHEIRO primeiro (3 maiores: valor, para que, empresa) e depois o resto em uma linha
        din, outros = [], 0
        for k, t in enumerate(linhas):
            if t.startswith("• R$") and len(din) < 3:
                emp = linhas[k + 1].replace("🏢", "").split("|")[0].strip() if k + 1 < len(linhas) and "🏢" in linhas[k + 1] else ""
                din.append(f"💰 {t[2:]}" + (f"\n   🏢 {emp}" if emp else ""))
            elif t.startswith("• R$"):
                outros += 1
        atos = sum(1 for t in linhas if t.startswith("• ") and not t.startswith("• R$"))
        linhas = din + ([f"➕ e mais {outros} valor(es) e {atos} ato(s) no PDF"] if outros or atos else [])
    corpo = []
    total = 0
    for t in linhas:
        if total + len(t) > 700 or len(corpo) >= 6:
            break
        corpo.append(_bold_names_and_values(t))
        total += len(t)
    fonte = re.sub(r"\s*\(.*?\)\s*", " ", _limpa(item.get("fonte", ""))).strip()
    rodape = " · ".join(x for x in (f"🕒 {_quando_curto(item.get('data_dado', ''))}" if item.get("data_dado") else "",
                                    f"🏛️ {_esc(fonte[:50])}" if fonte else "") if x)
    titulo = _bold_names_and_values(item.get("titulo", ""))
    partes = [topo, f"<b>{titulo}</b>" if "<b>" not in titulo else titulo]
    if corpo:
        partes += ["", "\n".join(corpo)]
    if rodape:
        partes += ["", f"<i>{rodape}</i>"]
    return "\n".join(partes)


def format_approved_post(item: Dict[str, Any]) -> str:
    etiqueta = _esc(item.get("etiqueta", "MONITORAMENTO JP"))
    titulo = _bold_names_and_values(item.get("titulo", ""))
    resumo = _bold_names_and_values(item.get("resumo", ""))
    posted_at = item.get("created_at") or fmt_dt()

    lines = [
        f"<b>✅ APROVADO — {etiqueta}</b>",
        "",
        f"<b>{titulo}</b>" if "<b>" not in titulo else titulo,
        "",
        resumo,
        "",
        f"<b>Fonte:</b> {_esc(item.get('fonte', 'Não informada'))}",
        f"<b>📅 {'Publicado no Instagram em' if str(item.get('id', '')).startswith('ig_') else 'Publicado oficialmente em'}:</b> {_format_date_line(item.get('data_dado', '')) if item.get('data_dado') else 'data não informada pela fonte'}",
        f"<i>🤖 Atualizado no grupo em: {_esc(posted_at)}</i>",
    ]
    if item.get("link"):
        lines.append(f"<b>Link:</b> {_esc(item['link'])}")
    if item.get("aviso"):
        lines.append(f"<i>Obs.: {_esc(item['aviso'])}</i>")
    return "\n".join(lines).strip()


def enviar_post_ou_pauta(tg: TelegramClient, chat_id: str, item: Dict[str, Any], msg_id: Optional[int] = None) -> None:
    """Card normal: post pronto (Instagram/WhatsApp). Alerta: pauta interna (nunca post publico)."""
    try:
        if str(item.get("id", "")).startswith("alr_"):
            tg.send_message(
                chat_id,
                "🗂️ <b>PAUTA PARA APURAR</b> (uso interno — não publicar como está)\n\n"
                f"<b>Assunto:</b> {_esc(item.get('titulo', ''))}\n"
                "1. Abrir o link oficial e conferir os números do card.\n"
                "2. Procurar contrato/licitação no PNCP e no Diário Oficial.\n"
                "3. Pedir explicação à Prefeitura/Câmara (Lei de Acesso à Informação, se preciso).\n"
                "4. Ouvir o outro lado (empresa/pessoa citada) antes de publicar.\n"
                f"🔗 {_esc(item.get('link', ''))}",
                reply_to_message_id=msg_id)
        else:
            tg.send_message(chat_id, "📲 <b>POST PRONTO</b> — toque e segure a próxima mensagem para copiar "
                            "(Instagram / WhatsApp / Facebook):", reply_to_message_id=msg_id)
            tg.send_message(chat_id, build_social_post(item), parse_mode=None)
    except Exception as e:
        print(f"[post] Erro ao montar post: {e}")


_AGENDA_PADRAO = {"dias_uteis_inicio": "06:00", "dias_uteis_fim": "22:00",
                  "fim_de_semana": ["08:00", "11:00", "14:00", "17:00", "20:00"]}
_DIAS_SEMANA = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]


def _agenda_cfg(cfg: Dict[str, Any] | None) -> Dict[str, Any]:
    ag = dict(_AGENDA_PADRAO)
    ag.update((cfg or {}).get("agenda_varredura") or {})
    return ag


def _no_horario_util(ag: Dict[str, Any], quando) -> bool:
    hm = quando.strftime("%H:%M")
    return quando.weekday() < 5 and ag["dias_uteis_inicio"] <= hm < ag["dias_uteis_fim"]


def varredura_liberada(cfg: Dict[str, Any] | None, state: Dict[str, Any], agora=None) -> bool:
    """Dia útil: varre de 5 em 5 min entre 06:00 e 22:00. Fim de semana: só nos 5 horários fixos.
    De noite (e fora dos horários do fim de semana) só varre se alguém tocar em 🔄 Atualizar agora."""
    agora = agora or now_sp()
    ag = _agenda_cfg(cfg)
    if agora.weekday() < 5:
        return _no_horario_util(ag, agora)
    hm = agora.strftime("%H:%M")
    passados = [h for h in sorted(ag["fim_de_semana"]) if h <= hm]
    if not passados:
        return False
    slot = agora.strftime("%Y-%m-%d ") + passados[-1]
    return str(state.get("ultima_varredura") or "") < slot


def proxima_varredura_txt(cfg: Dict[str, Any] | None, agora=None) -> str:
    """'em ~8 min' durante o horário útil; senão o próximo horário marcado (ex.: 'amanhã às 06:00')."""
    from datetime import timedelta as _td
    agora = agora or now_sp()
    ag = _agenda_cfg(cfg)
    if _no_horario_util(ag, agora + _td(minutes=8)):
        return "Próxima em ~8 min."
    for d in range(0, 8):
        dia = (agora + _td(days=d)).date()
        horas = [ag["dias_uteis_inicio"]] if dia.weekday() < 5 else sorted(ag["fim_de_semana"])
        for h in horas:
            if d == 0 and h <= agora.strftime("%H:%M"):
                continue
            quando = "hoje" if d == 0 else ("amanhã" if d == 1 else _DIAS_SEMANA[dia.weekday()])
            return f"Próxima {quando} às {h}. Para procurar antes, toque em 🔄 Atualizar agora."
    return "Próxima em breve."


def atualizar_aviso_varredura(tg: TelegramClient, chat_id: str, state: Dict[str, Any], novos: int,
                              cfg: Dict[str, Any] | None = None) -> None:
    """Aviso curto de que a varredura rodou.
    - Sem novidades: edita a MESMA mensagem no lugar (nao manda mensagem nova nem repete o Menu).
    - Com novidades: apaga o aviso anterior e manda o novo no fim (com 1 Menu limpo embaixo)."""
    agora = fmt_dt()[-5:]
    if not novos and (now_sp().hour >= 18 or now_sp().hour < 6):
        return  # depois das 18h: sem novidade, sem mensagem (nao incomoda a noite)
    prox = proxima_varredura_txt(cfg)
    if novos:
        txt = f"✅ Varredura {agora}: <b>{novos} novidade(s)</b> (acima). {prox}"
    else:
        txt = f"🔎 Varredura {agora}: nada novo nas fontes. {prox}"
    antigo = state.get("aviso_varredura_id")
    if not novos and antigo:
        # Atualiza no lugar sem poluir o chat e sem disparar novo 📌 Menu
        res_ed = tg.edit_message_text(chat_id, int(antigo), txt)
        if res_ed.get("ok") or "not modified" in str(res_ed.get("description", "")).lower():
            return
    if antigo:
        try:
            tg.delete_message(chat_id, int(antigo))
        except Exception:
            pass
    res = tg.send_message(chat_id, txt, reply_markup=build_shortcut_menu_markup())
    if res.get("ok"):
        state["aviso_varredura_id"] = res["result"]["message_id"]


def build_social_post(item: Dict[str, Any]) -> str:
    """Post pronto (Instagram/WhatsApp): manchete + o que aconteceu + data + fonte oficial + hashtags. Texto puro."""
    from audio import _frase_item, _sem_numeros

    info = _frase_item(item)
    tipo = str(item.get("id", "")).split("_")[0]
    frases = [f for f in info["frases"] if f.strip(". ") and "não ficou disponível" not in f]
    corpo = re.sub(r"\s+", " ", " ".join(frases[:3])).strip()
    corpo = re.sub(r"\.{2,}", ".", corpo)
    cidade_t = "Dracena" if "DRACENA" in str(item.get("etiqueta", "")).upper() else "Junqueirópolis"
    res = str(item.get("resumo", ""))
    if tipo == "pncp":
        org = re.search(r"Órgão:\s*(.+)", res)
        quem = f"Prefeitura de {cidade_t}" if not org or re.search(r"munic[ií]pio|prefeitura", org.group(1), re.I) \
            else org.group(1).strip().title()
        manchete = f"{quem} abre licitação"
        corpo = re.sub(r"^Abriu ", f"A {quem} abriu " if quem.startswith("Prefeitura") else f"{quem} abriu ", corpo)
    elif tipo == "via":
        m = re.search(r"VIAGEM E GASTO — 👤 (.+)", str(item.get("tag_header", "")))
        quem = m.group(1).strip() if m and "relatório" not in m.group(1).lower() else "Vereador"
        onde = re.search(r"Onde foi:\s*(.+)", res)
        manchete = f"Vereador {quem} viaja a {onde.group(1).strip()}" if onde and quem != "Vereador" else "Viagem oficial de vereador"
    elif tipo == "lei":
        manchete = f"Câmara de {cidade_t} publica ato oficial"
    elif tipo == "do":
        manchete = f"Diário Oficial de {cidade_t}: o que foi publicado" if corpo else f"Nova edição do Diário Oficial de {cidade_t}"
        corpo = corpo or "Confira a edição completa no link oficial."
    elif tipo in ("tce", "tcep"):
        manchete = f"Para onde foi o dinheiro da Prefeitura de {cidade_t}"
    else:
        primeira = re.split(r"(?<=[a-z0-9)])\.\s", corpo or str(item.get("titulo", "")), maxsplit=1)[0]
        manchete = primeira if len(primeira) <= 110 else f"Novidade oficial em {cidade_t}"
        if corpo.startswith(primeira):
            corpo = corpo[len(primeira):].strip(" .")
    resto = corpo
    cidade = "Dracena" if "DRACENA" in str(item.get("etiqueta", "")).upper() and "JUNQ" not in str(item.get("etiqueta", "")).upper() \
        else "Junqueirópolis"
    dinfo = describe_event_date(str(item.get("data_dado", "")))
    quando = f"{dinfo['date_fmt']} ({dinfo['weekday']})" if dinfo.get("parsed") else str(item.get("data_dado", ""))
    linhas = [f"📢 {manchete.rstrip('.')}", ""]
    if resto:
        linhas += [resto.rstrip(".") + ".", ""]
    linhas.append(f"📅 {quando}")
    linhas.append(f"📎 Fonte oficial: {item.get('fonte', '')}")
    link, pdf = item_links(item)
    if link or pdf:
        linhas.append(f"🔗 {link or pdf}")
    tags = ["#" + cidade.replace(" ", ""), "#AltaPaulista", "#Transparência"]
    if "via" == str(item.get("id", "")).split("_")[0]:
        tags.append("#Câmara")
    if str(item.get("id", "")).startswith(("pncp", "do")):
        tags.append("#DinheiroPúblico")
    linhas += ["", " ".join(tags)]
    return _sem_numeros("\n".join(linhas)) if False else "\n".join(linhas)


def format_batch_summary(sent_items: List[Dict[str, Any]]) -> str:
    """Resumo explicativo automático enviado logo após cada lote de novos itens."""
    agora_str = fmt_dt()
    lines: List[str] = [
        f"<b>📌 RESUMO DA ATUALIZAÇÃO ({len(sent_items)} novo(s) item(ns))</b>",
        f"<i>🤖 Atualizado em: {_esc(agora_str)} — cada item mostra a data oficial de publicação</i>",
        "",
    ]
    for idx, it in enumerate(sent_items, 1):
        etq = _esc(_limpa(it.get("etiqueta", "MONITORAMENTO JP")))
        titulo = _bold_names_and_values(it.get("titulo", "")[:110])
        resumo_raw = _limpa(it.get("resumo", ""))

        # Extrai valores R$ encontrados no item
        vals = list(dict.fromkeys(re.findall(r"R\$\s*[\d\.]+,\d{2}", f"{it.get('titulo', '')} {resumo_raw}")))
        vals_str = " | Valores: " + ", ".join(f"<b>{_esc(v)}</b>" for v in vals[:3]) if vals else ""
        if it.get("valor_fmt"):  # valor sempre com "para que"
            vals_str = f"\n   💰 <b>{_esc(it['valor_fmt'])}</b>" + (
                f" — para: {_esc(it.get('valor_para', ''))}" if it.get("valor_para") else "")

        # Extrai ideia clara (2-3 linhas, em negrito) sem repetir prefixos tecnicos
        explicacao = ""
        significado = _limpa(it.get("prop_explica", ""))
        eh_proposta = bool(it.get("prop_assunto")) or "câmara" in etq.lower() or "lei" in etq.lower()
        for ln in resumo_raw.splitlines():
            ln_s = ln.strip()
            if not ln_s:
                continue
            low = ln_s.lower()
            if not explicacao and ("linguagem simples:" in low or "final de semana:" in low or ln_s.startswith("• ")):
                explicacao = re.sub(
                    r"^(?:📌\s*)?(?:o que prop[õo]e|o que [ée]|em linguagem simples)\s*(?:\([^)]*\))?:\s*",
                    "",
                    ln_s,
                    flags=re.I,
                ).strip()
            elif not significado and ("o que isso significa:" in low):
                significado = re.sub(r"^(?:📖\s*)?o que isso significa:\s*", "", ln_s, flags=re.I).strip()
        if not explicacao:
            explicacao = resumo_raw.splitlines()[0].strip() if resumo_raw.splitlines() else ""
            explicacao = re.sub(
                r"^(?:📌\s*)?(?:o que prop[õo]e|o que [ée]|em linguagem simples)\s*(?:\([^)]*\))?:\s*",
                "",
                explicacao,
                flags=re.I,
            ).strip()
        if significado and significado.lower() not in explicacao.lower():
            explicacao = f"{explicacao.rstrip('.')} — na prática: {significado}"
        if len(explicacao) > 240:
            corte = explicacao[:240]
            fim = max(corte.rfind(". "), corte.rfind("; "))
            explicacao = corte[:fim + 1] if fim > 120 else corte.rsplit(" ", 1)[0] + "…"
        rotulo_exp = "Propõe" if eh_proposta else "Resumo"

        quando = _format_date_line(it.get("data_dado", ""))
        link, pdf = item_links(it)
        link_txt = ""
        if link and link != pdf:
            link_txt += f'\n   🔗 <a href="{_esc(link)}">Abrir no site oficial</a>'
        if pdf:
            link_txt += f'\n   📥 <a href="{_esc(pdf)}">Baixar PDF</a>'
        lines.append(
            f"{cor_do_item(it)} <b>{etq}</b>: {titulo}{vals_str}\n"
            f"   📅 Publicado: {quando}\n"
            + (f"   📝 {rotulo_exp}: <b>{_esc(explicacao)}</b>" if explicacao.strip() else "").rstrip()
            + link_txt
        )

    lines.append("")
    lines.append("<i>Resumo automático do lote — enviado sozinho, só com fontes oficiais.</i>")
    full = "\n".join(lines).strip()
    if len(full) > 3950:
        full = full[:3900] + "\n...\n<i>Resumo truncado pelo limite do Telegram.</i>"
    return full


def enqueue_and_notify(
    tg: TelegramClient,
    chat_id: str,
    state: Dict[str, Any],
    items: List[Dict[str, Any]],
    max_per_run: int = 8,
) -> int:
    sent = 0
    sent_items: List[Dict[str, Any]] = []
    queue = state.setdefault("queue", {})
    seen = state.setdefault("seen_ids", [])
    hashes = state.setdefault("content_hashes", [])

    # Garante Alerta Civil sempre no topo
    items_sorted = sorted(items, key=lambda x: (int(x.get("priority", 9)), x.get("id", "")))
    for item in items_sorted[:max_per_run]:
        item_id = item["id"]
        if item_id in seen:
            continue
        item["status"] = "AGUARDANDO APROVAÇÃO" if MODO_APROVACAO else "AUTOMÁTICO"
        item["created_at"] = fmt_dt()

        text = format_queue_message(item) if MODO_APROVACAO else format_card_pro(item)
        _lk, _pdf = item_links(item)
        prev = _lk if _lk and not re.search(r"\.pdf($|\?)|/download/", _lk or "", re.I) else None
        res = tg.send_message(chat_id, text, reply_markup=build_buttons(item_id, item), preview_url=prev)
        if res.get("ok"):
            msg_id = res["result"]["message_id"]
            item["message_id"] = msg_id
            queue[item_id] = item
            seen.append(item_id)
            if item.get("content_hash"):
                hashes.append(item["content_hash"])
            sent_items.append(item)
            sent += 1
        else:
            print(f"[telegram] Falha ao enviar {item_id}: {res}")

    # Resumo do lote so quando chegam 3+ novidades juntas (menos poluicao)
    if len(sent_items) >= 3:
        menu = build_shortcut_menu_markup()
        url_btns: List[Dict[str, str]] = []
        for idx, it in enumerate(sent_items, 1):
            link, pdf = item_links(it)
            if link and link != pdf:
                url_btns.append({"text": f"🔗 Abrir {idx}", "url": link})
            if pdf:
                url_btns.append({"text": f"📥 PDF {idx}", "url": pdf})
        url_rows = [url_btns[i:i + 3] for i in range(0, min(len(url_btns), 12), 3)]
        resumo_txt = format_batch_summary(sent_items)
        state["ultimo_resumo"] = resumo_txt  # para o botao "Ouvir resumo"
        ouvir_row = [[{"text": "🔊 Ouvir este resumo", "callback_data": "ouvir:resumo"}]]
        tg.send_message(
            chat_id,
            resumo_txt,
            reply_markup={"inline_keyboard": ouvir_row + url_rows + menu["inline_keyboard"]},
        )

    return sent


def process_updates(
    tg: TelegramClient,
    chat_id: str,
    owner_id: int,
    state: Dict[str, Any],
    publish_chat_id: str = "",
    cfg: Optional[Dict[str, Any]] = None,
    poll_timeout: int = 0,
) -> int:
    last_id = int(state.get("last_update_id") or 0)
    offset = last_id + 1 if last_id > 0 else None
    updates = tg.get_updates(offset=offset, timeout=poll_timeout)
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

            quem = nome_ouvinte(cfg, from_id)
            somente_dono = data.split(":", 1)[0] in ("approve", "ignore", "edit", "apagar")
            if from_id != owner_id and somente_dono:
                tg.answer_callback_query(cb_id, "Só o Jeff pode fazer isso.", show_alert=True)
                continue

            if ":" not in data:
                tg.answer_callback_query(cb_id, "Ação inválida.")
                continue

            action, item_id = data.split(":", 1)

            # 🗑️ Apagar audios de um dia (so o dono; so audios, nunca texto)
            if action == "apagar":
                escolha, _, dia_ref = item_id.partition(":")
                if escolha != "sim":
                    tg.answer_callback_query(cb_id, "Ok, os áudios ficam.")
                    if msg_id:
                        tg.edit_message_text(msg_chat_id, msg_id, "🗑️ Áudios mantidos.", reply_markup={"inline_keyboard": []})
                    processed += 1
                    continue
                tg.answer_callback_query(cb_id, "Apagando os áudios...")
                lst = state.setdefault("audios_enviados", [])
                alvo = [a for a in lst if a.get("em", "").startswith(dia_ref)]
                ok_n = falhou = 0
                for a in alvo:
                    r = tg.delete_message(a.get("chat") or msg_chat_id, int(a["id"]))
                    if r.get("ok"):
                        ok_n += 1
                    else:
                        falhou += 1
                state["audios_enviados"] = [a for a in lst if a not in alvo]
                txt = f"🗑️ Apaguei <b>{ok_n}</b> áudio(s) de {dia_ref[8:10]}/{dia_ref[5:7]}. Os textos continuam."
                if falhou:
                    txt += f" ({falhou} não deu: passou de 48 h ou já tinha sido apagado.)"
                if msg_id:
                    tg.edit_message_text(msg_chat_id, msg_id, txt, reply_markup={"inline_keyboard": []})
                processed += 1
                continue

            # 📲 Post pronto / 🗂️ pauta (sem precisar aprovar)
            if action == "post":
                it_post = queue.get(item_id)
                if not it_post:
                    tg.answer_callback_query(cb_id, "Não encontrei esse card.")
                    continue
                tg.answer_callback_query(cb_id, "Montando...")
                enviar_post_ou_pauta(tg, msg_chat_id, it_post, msg_id)
                processed += 1
                continue

            # 📰 Resumo por assunto (res:<filtro>:<horas>)
            if action == "tempo":  # resposta da conferencia "choveu?" -> placar
                from tempo import responder, detalhes_txt
                pid, _, resp = item_id.partition(":")
                if pid == "det":  # botao 📊 Ver detalhes
                    tg.answer_callback_query(cb_id, "Detalhes")
                    tg.send_message(msg_chat_id, detalhes_txt(state, resp))
                    processed += 1
                    continue
                txt = responder(state, pid, resp)
                tg.answer_callback_query(cb_id, "Registrado!")
                if msg_id:
                    tg.edit_message_text(msg_chat_id, msg_id, txt, reply_markup={"inline_keyboard": []})
                processed += 1
                continue

            if action == "res":
                filtro_r, _, horas_r = item_id.partition(":")
                if not horas_r:  # escolheu o assunto: pergunta o periodo
                    tg.answer_callback_query(cb_id, "Escolha o período")
                    rotulo = {"geral": "Geral", "regiao": "Região (Alta Paulista)", "junqueiropolis": "Junqueirópolis",
                              "dracena": "Dracena", "vereadores": "Vereadores", "imprensa": "Imprensa regional"}.get(
                        filtro_r, filtro_r.capitalize())
                    tg.send_message(msg_chat_id, f"⏱️ <b>Resumo — {_esc(rotulo)}</b>: de quanto tempo?",
                                    reply_markup=build_periodo_markup(filtro_r))
                    processed += 1
                    continue
                tg.answer_callback_query(cb_id, "📰 Montando o resumo (texto + áudio)...")
                enviar_boletim(tg, msg_chat_id, state, horas=int(horas_r), filtro=filtro_r, cfg=cfg, ouvinte=quem)
                processed += 1
                continue

            # 🔊 Ouvir: card, resumo do lote ou boletim
            if action == "ouvir":
                if item_id == "resumo":
                    texto = state.get("ultimo_resumo", "")
                else:
                    it_ouvir = queue.get(item_id)
                    texto = format_queue_message(it_ouvir) if it_ouvir else ""
                if not texto:
                    tg.answer_callback_query(cb_id, "Não encontrei esse texto para ler.")
                    continue
                tg.answer_callback_query(cb_id, "🔊 Gerando o áudio (uns segundos)...")
                enviar_audio(tg, msg_chat_id, texto, legenda="🔊 Áudio do card", reply_to=msg_id)
                processed += 1
                continue

            # Atalhos do Painel Fixado (menu:...)
            if action == "menu":
                key = item_id.strip().lower()
                if key == "resumos":
                    tg.answer_callback_query(cb_id, "Escolha o resumo")
                    tg.send_message(msg_chat_id, "<b>📰 RESUMOS POR ASSUNTO</b>\nToque no assunto e depois escolha o período "
                                    "(1 hora, 24 horas, 7 dias ou 30 dias). Chega por escrito e em áudio.",
                                    reply_markup=build_resumos_markup())
                    processed += 1
                    continue
                if key == "vereadores":
                    tg.answer_callback_query(cb_id, "Vereadores")
                    tg.send_message(msg_chat_id, "<b>👤 VEREADORES DE JUNQUEIRÓPOLIS</b>\nToque em um nome para o dossiê "
                                    "individual, em <b>Varredura de todos</b> para o resumo da Câmara, ou chame o "
                                    "<b>Sherlock</b> para investigar.", reply_markup=build_vereadores_markup())
                    processed += 1
                    continue
                if key == "painel":
                    tg.answer_callback_query(cb_id)
                    tg.send_message(msg_chat_id, "<b>📌 Painel</b>", reply_markup=build_shortcut_menu_markup())
                    processed += 1
                    continue
                if key == "sherlockver":
                    tg.answer_callback_query(cb_id, "🕵️ Sherlock investigando os vereadores...")
                    from sherlock_vereadores import investigar_vereadores
                    investigar_vereadores(tg, msg_chat_id, cfg or {}, state)
                    tg.send_message(msg_chat_id, "👤 Vereadores:", reply_markup=build_vereadores_markup())
                    processed += 1
                    continue
                if key == "todosvereadores":
                    key = "vereadores"  # dossie geral da Camara (o que o botao fazia antes)
                if key == "atualizar":
                    state["varredura_forcada"] = True
                    tg.answer_callback_query(cb_id, "🔄 Procurando agora nas fontes oficiais...")
                    tg.send_message(msg_chat_id, f"🔄 {quem} pediu: procurando agora nas fontes oficiais. "
                                                 "Já aviso o resultado.")
                    processed += 1
                    continue
                if key == "audio":
                    tg.answer_callback_query(cb_id, "📰 Montando o boletim (texto + áudio)...")
                    enviar_boletim(tg, msg_chat_id, state, cfg=cfg, ouvinte=quem)
                    processed += 1
                    continue
                if key == "relatorio":
                    tg.answer_callback_query(cb_id, "Gerando relatório diário (texto + áudio)...")
                    rel = build_daily_report_junqueiropolis(cfg or {}, state)
                    tg.send_message(msg_chat_id, rel, reply_markup=build_shortcut_menu_markup())
                    enviar_audio(tg, msg_chat_id, f"Fala, {quem}! " + rel, legenda="🔊 Relatório em áudio")
                elif key == "fila":
                    tg.answer_callback_query(cb_id, "Consultando fila...")
                    pending = [
                        it for it in queue.values()
                        if it.get("status") in ("AGUARDANDO APROVAÇÃO", "AGUARDANDO EDIÇÃO")
                    ]
                    pending.sort(key=lambda x: (int(x.get("priority", 9)), x.get("created_at", "")))
                    if not pending:
                        tg.send_message(msg_chat_id, "📋 Fila de aprovação vazia no momento.", reply_markup=build_shortcut_menu_markup())
                    else:
                        lines = ["<b>📋 FILA DE APROVAÇÃO (Alerta Civil sempre no topo):</b>"]
                        for idx, it in enumerate(pending[:15], 1):
                            lines.append(
                                f"{idx}. <b>[{_esc(it['etiqueta'])}]</b> {_esc(it['titulo'][:80])} "
                                f"(ID: <code>{_esc(it['id'])}</code>)"
                            )
                        tg.send_message(msg_chat_id, "\n".join(lines), reply_markup=build_shortcut_menu_markup())
                else:
                    tg.answer_callback_query(cb_id, f"Montando resumo de {key}...")
                    dos = build_dossier(cfg or {}, state, key)
                    tg.send_message(msg_chat_id, dos, reply_markup=build_shortcut_menu_markup())
                    enviar_audio(tg, msg_chat_id, f"Fala, {quem}! " + dos, legenda="🔊 Dossiê em áudio")
                processed += 1
                continue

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
                enviar_post_ou_pauta(tg, msg_chat_id, item, msg_id)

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
                    f"✏️ Modo edição ativado para <code>{_esc(item_id)}</code>.\n"
                    f"Envie no grupo:\n<code>/editar {_esc(item_id)} Seu novo texto aqui</code>",
                    reply_to_message_id=msg_id,
                )
                processed += 1

        # 2) Comandos do administrador (/fila e /editar)
        message = upd.get("message")
        if message:
            from_id = int(message.get("from", {}).get("id", 0))
            text = (message.get("text") or "").strip()
            quem = nome_ouvinte(cfg, from_id)
            # Outras pessoas do grupo: so leitura (boletim, resumos, menu, relatorio, fila, dossie). Editar: so o dono.
            if from_id != owner_id and text.startswith("/editar"):
                continue
            msg_chat_id = str(message.get("chat", {}).get("id", chat_id))

            if text.startswith("/boletim"):
                resto = text[len("/boletim"):].strip()
                enviar_boletim(tg, msg_chat_id, state, horas=_horas_do_texto(resto, 1) if resto else 24, cfg=cfg,
                               ouvinte=quem)
                processed += 1

            elif text.startswith("/resumo"):
                # /resumo anderson 30 | /resumo vereadores | /resumo regiao 7 | /resumo (abre o menu)
                partes_cmd = text.split()[1:]
                if not partes_cmd:
                    tg.send_message(msg_chat_id, "<b>📰 RESUMOS POR ASSUNTO</b>", reply_markup=build_resumos_markup())
                else:
                    alvo_txt = " ".join(p_ for p_ in partes_cmd if not re.fullmatch(r"\d+\s*[a-z]*", p_.lower()))
                    alvo_txt = {"região": "regiao", "regional": "regiao", "geral": "geral", "junq": "junqueiropolis",
                                "junqueirópolis": "junqueiropolis"}.get(alvo_txt.lower(), alvo_txt)
                    padrao = 30 if alvo_txt.lower() not in ("geral", "vereadores", "dracena", "regiao", "imprensa",
                                                            "junqueiropolis") else 7
                    resto = " ".join(p_ for p_ in partes_cmd if re.fullmatch(r"\d+\s*[a-z]*", p_.lower()))
                    enviar_boletim(tg, msg_chat_id, state, horas=_horas_do_texto(resto, padrao) if resto else 24 * padrao,
                                   filtro=alvo_txt, cfg=cfg, ouvinte=quem)
                processed += 1
                processed += 1

            elif text.startswith("/atualizar"):
                state["varredura_forcada"] = True
                tg.send_message(msg_chat_id, f"🔄 {quem} pediu: procurando agora nas fontes oficiais. Já aviso o resultado.")
                processed += 1

            elif text.startswith("/tempo") or text.startswith("/placar"):
                from tempo import agora_txt, placar_txt
                from collectors import now_sp as _now
                tg.send_message(msg_chat_id, (agora_txt(cfg or {}, _now()) + "\n\n" if text.startswith("/tempo") else "")
                                + placar_txt(state), reply_markup=build_shortcut_menu_markup())
                processed += 1

            elif text.startswith("/menu"):
                send_shortcut_menu(tg, msg_chat_id, try_pin=True)
                processed += 1

            elif text.startswith("/relatorio") or text.startswith("/resumo"):
                report_text = build_daily_report_junqueiropolis(cfg or {}, state)
                tg.send_message(msg_chat_id, report_text, reply_markup=build_shortcut_menu_markup())
                enviar_audio(tg, msg_chat_id, f"Fala, {quem}! " + report_text, legenda="🔊 Relatório em áudio")
                processed += 1

            elif text.startswith("/fila"):
                pending = [
                    it for it in queue.values()
                    if it.get("status") in ("AGUARDANDO APROVAÇÃO", "AGUARDANDO EDIÇÃO")
                ]
                pending.sort(key=lambda x: (int(x.get("priority", 9)), x.get("created_at", "")))
                if not pending:
                    tg.send_message(msg_chat_id, "📋 Fila de aprovação vazia no momento.", reply_markup=build_shortcut_menu_markup())
                else:
                    lines = ["<b>📋 FILA DE APROVAÇÃO (Alerta Civil sempre no topo):</b>"]
                    for idx, it in enumerate(pending[:15], 1):
                        lines.append(
                            f"{idx}. <b>[{_esc(it['etiqueta'])}]</b> {_esc(it['titulo'][:80])} "
                            f"(ID: <code>{_esc(it['id'])}</code>)"
                        )
                    tg.send_message(msg_chat_id, "\n".join(lines), reply_markup=build_shortcut_menu_markup())
                processed += 1

            elif text.startswith("/editar "):
                parts = text.split(" ", 2)
                if len(parts) < 3:
                    tg.send_message(msg_chat_id, "Use: <code>/editar ID novo texto</code>")
                    continue
                item_id, new_body = parts[1].strip(), parts[2].strip()
                item = queue.get(item_id)
                if not item:
                    tg.send_message(msg_chat_id, f"ID <code>{_esc(item_id)}</code> não encontrado na fila.")
                    continue
                item["resumo"] = new_body
                item["status"] = "AGUARDANDO APROVAÇÃO"
                updated_text = format_queue_message(item)
                if item.get("message_id"):
                    tg.edit_message_text(
                        msg_chat_id,
                        int(item["message_id"]),
                        updated_text,
                        reply_markup=build_buttons(item_id, item),
                    )
                else:
                    tg.send_message(msg_chat_id, updated_text, reply_markup=build_buttons(item_id, item))
                tg.send_message(msg_chat_id, f"✏️ Item <code>{_esc(item_id)}</code> atualizado e pronto para Aprovar/Ignorar.")
                processed += 1

            else:
                query = extract_natural_query(cfg or {}, text) if from_id == owner_id else None
                if query:
                    dossier_text = build_dossier(cfg or {}, state, query)
                    tg.send_message(msg_chat_id, dossier_text, reply_markup=build_shortcut_menu_markup())
                    enviar_audio(tg, msg_chat_id, f"Fala, {quem}! " + dossier_text, legenda="🔊 Dossiê em áudio")
                    processed += 1

    state["last_update_id"] = last_id
    return processed
