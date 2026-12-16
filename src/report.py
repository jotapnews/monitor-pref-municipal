import html
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from collectors import (
    clean_html,
    detect_destaque_junqueiropolis,
    fetch_text,
    fmt_brl,
    fmt_dt,
    now_sp,
    parse_brl,
)
from tcesp import summarize_prefeitura_gastos

TZ_SP = timezone(timedelta(hours=-3))
BRL_RE = re.compile(r"(~?R\$\s*[\d\.]+,\d{2}(?:/(?:mês|dia))?)")


def _esc(text: str) -> str:
    return html.escape(str(text or ""), quote=False)


def _bold_brl(text: str) -> str:
    return BRL_RE.sub(r"<b>\1</b>", _esc(text))


def _get_live_viagens_summary(cfg: Dict[str, Any]) -> List[str]:
    cidade = cfg.get("cidades", {}).get("junqueiropolis", {})
    url = cidade.get("relatorio_viagens_url", "")
    if not url:
        return []
    try:
        page = fetch_text(url, timeout=18)
    except Exception:
        return []

    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I)
    gastos_por_vereador: Dict[str, float] = {}
    total_geral = 0.0
    qtd_viagens = 0
    ultimas: List[str] = []

    for row in rows:
        link_m = re.search(r'href=["\']([^"\']*/portal/relatorio-viagem/\d+/[^"\']*)["\']', row, re.I)
        if not link_m:
            continue
        qtd_viagens += 1
        trip_link = urllib.parse.urljoin(url, link_m.group(1))
        cells = [clean_html(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)]
        row_txt = clean_html(row)
        num = cells[0] if len(cells) > 0 else "Viagem"
        data_v = cells[1] if len(cells) > 1 else ""
        local = cells[2] if len(cells) > 2 else ""
        valor_num = parse_brl(cells[3] if len(cells) > 3 else row_txt)
        total_geral += valor_num

        slug_text = urllib.parse.unquote(trip_link).replace("-", " ").replace("/", " ")
        _, nomes = detect_destaque_junqueiropolis(cfg, slug_text + " " + row_txt)
        if nomes:
            cota = valor_num / len(nomes)
            for nm in nomes:
                gastos_por_vereador[nm] = gastos_por_vereador.get(nm, 0.0) + cota
        if len(ultimas) < 3:
            quem = ", ".join(nomes) if nomes else "Ver relatório"
            ultimas.append(
                f"• <b>{_esc(quem)}</b> — {_esc(local)} (<b>{_esc(fmt_brl(valor_num))}</b> em {_esc(data_v)})"
            )

    if qtd_viagens == 0:
        return []

    inicio_mandato = datetime(2025, 1, 1, tzinfo=TZ_SP)
    dias = max(1, (now_sp() - inicio_mandato).days)
    meses = max(1.0, dias / 30.44)

    lines = [
        f"Total nas {qtd_viagens} viagens listadas: <b>{_esc(fmt_brl(total_geral))}</b> "
        f"(<b>~{_esc(fmt_brl(total_geral / meses))}/mês</b> | <b>~{_esc(fmt_brl(total_geral / dias))}/dia</b>)"
    ]
    if gastos_por_vereador:
        top = sorted(gastos_por_vereador.items(), key=lambda x: x[1], reverse=True)[:5]
        lines.append("Ranking de gastos:")
        for i, (nm, val) in enumerate(top, 1):
            lines.append(
                f"{i}. <b>{_esc(nm)}</b>: <b>{_esc(fmt_brl(val))}</b> "
                f"(<b>~{_esc(fmt_brl(val / meses))}/mês</b>)"
            )
    if ultimas:
        lines.append("Últimas viagens:")
        lines.extend(ultimas)
    lines.append(f"Link oficial viagens: {_esc(url)}")
    return lines


def build_daily_report_junqueiropolis(cfg: Dict[str, Any], state: Dict[str, Any]) -> str:
    agora = now_sp()
    hoje_str = agora.strftime("%d/%m/%Y")
    junq = cfg.get("cidades", {}).get("junqueiropolis", {})
    queue = state.get("queue", {})

    # Filtra itens de Junqueirópolis / Alerta Civil / Alta Paulista
    junq_items = []
    for it in queue.values():
        etq = (it.get("etiqueta") or "").upper()
        hdr = (it.get("tag_header") or "").upper()
        if any(k in etq or k in hdr for k in ("JUNQ", "ALERTA CIVIL", "ALTA PAULISTA")):
            junq_items.append(it)

    # Separa itens de hoje vs recentes
    hoje_items = [it for it in junq_items if str(it.get("created_at", "")).startswith(hoje_str)]
    base_items = hoje_items if hoje_items else junq_items

    alertas = [it for it in base_items if int(it.get("priority", 9)) == 1]
    diarios = [it for it in base_items if "DIÁRIO OFICIAL" in (it.get("etiqueta") or "").upper()]
    leis = [it for it in base_items if "LEI" in (it.get("etiqueta") or "").upper()]
    politicos = [
        it for it in base_items
        if any(k in (it.get("etiqueta") or "").upper() for k in ("PREFEITO", "VEREADOR", "CÂMARA"))
        and it not in leis
    ]
    outros = [
        it for it in base_items
        if it not in alertas and it not in diarios and it not in leis and it not in politicos
        and "VIAGENS" not in (it.get("etiqueta") or "").upper()
    ]

    pendentes = sum(1 for it in queue.values() if it.get("status") in ("AGUARDANDO APROVAÇÃO", "AGUARDANDO EDIÇÃO"))
    aprovados = sum(1 for it in queue.values() if it.get("status") == "APROVADO")
    ignorados = sum(1 for it in queue.values() if it.get("status") == "IGNORADO")

    lines: List[str] = [
        f"<b>📊 RELATÓRIO DIÁRIO — 🟢 [JUNQUEIRÓPOLIS]</b>",
        f"<b>Data/Hora:</b> {_esc(fmt_dt(agora))}",
        *( [f"<b>Fila de aprovação:</b> <b>{pendentes}</b> pendente(s) | <b>{aprovados}</b> aprovado(s) | <b>{ignorados}</b> ignorado(s)"]
           if cfg.get("modo_aprovacao") else [] ),
        "",
    ]

    # 1) Alerta Civil
    lines.append("<b>🚨 ALERTAS CIVIS E CLIMA</b>")
    if alertas:
        for a in alertas[:3]:
            lines.append(f"• <b>{_esc(a.get('titulo', ''))}</b> — {_esc(a.get('data_dado', ''))} ({_esc(a.get('link', ''))})")
    else:
        lines.append("• Nenhum alerta civil novo pendente hoje.")
    lines.append("")

    # 2) Gastos da Prefeitura (TCE-SP) e Viagens da Câmara: só aparecem se houver NOVOS gastos/atualizações
    import hashlib
    tce = summarize_prefeitura_gastos("junqueiropolis", orgao_filter="PREFEITURA")
    if tce:
        tce_sig = hashlib.sha1(
            f"{tce['ano']}|{tce['mes_nome']}|{tce['total_pago_fmt']}|{tce['total_empenhado_fmt']}".encode("utf-8")
        ).hexdigest()[:12]
        if tce_sig != state.get("report_tce_hash"):
            state["report_tce_hash"] = tce_sig
            lines.append("<b>💰 NOVOS GASTOS DO PREFEITO / PREFEITURA (TCE-SP)</b>")
            lines.append(
                f"Mês oficial mais recente (<b>{_esc(tce['mes_nome'])}/{tce['ano']}</b>): "
                f"Pago <b>{_esc(tce['total_pago_fmt'])}</b> | Empenhado <b>{_esc(tce['total_empenhado_fmt'])}</b>"
            )
            lines.append("Top fornecedores pagos:")
            for idx, (nm, vfmt) in enumerate(tce["top_fornecedores"][:5], 1):
                lines.append(f"{idx}. <b>{_esc(nm)}</b>: <b>{_esc(vfmt)}</b>")
            lines.append(f"Conferir no TCE-SP: {_esc(tce['portal_url'])}")
            lines.append("")

    viagens_lines = _get_live_viagens_summary(cfg)
    if viagens_lines:
        viag_sig = hashlib.sha1("\n".join(viagens_lines).encode("utf-8")).hexdigest()[:12]
        if viag_sig != state.get("report_viagens_hash"):
            state["report_viagens_hash"] = viag_sig
            lines.append("<b>✈️ NOVAS VIAGENS E GASTOS DOS VEREADORES (CÂMARA)</b>")
            lines.extend(viagens_lines)
            lines.append("")

    # 3) Prefeito e Vereadores
    lines.append("<b>🏛️ PREFEITO (Neto Furini) E VEREADORES</b>")
    if politicos:
        for p in politicos[:4]:
            lines.append(f"• <b>{_esc(p.get('etiqueta', ''))}</b>: {_bold_brl(p.get('titulo', '')[:110])} ({_esc(p.get('link', ''))})")
    else:
        lines.append("• Sem novas publicações registradas sobre Prefeito/Vereadores hoje.")
    lines.append("")

    # 4) Leis e Atos da Câmara
    lines.append("<b>⚖️ LEIS E ATOS DA CÂMARA</b>")
    if leis:
        for l in leis[:3]:
            lines.append(f"• <b>{_esc(l.get('etiqueta', ''))}</b> — {_esc(l.get('data_dado', ''))} ({_esc(l.get('link', ''))})")
    else:
        lines.append("• Sem novas leis/atos registrados hoje.")
    lines.append("")

    # 5) Diário Oficial e outras notícias
    lines.append("<b>📄 DIÁRIO OFICIAL E OUTRAS INFORMAÇÕES</b>")
    if diarios:
        for d in diarios[:2]:
            lines.append(f"• <b>{_esc(d.get('titulo', ''))}</b> ({_esc(d.get('data_dado', ''))}) — {_esc(d.get('link', ''))}")
    if outros:
        for o in outros[:3]:
            lines.append(f"• <b>{_esc(o.get('etiqueta', ''))}</b>: {_bold_brl(o.get('titulo', '')[:100])}")
    if not diarios and not outros:
        lines.append("• Sem novas edições do Diário Oficial ou alertas extras hoje.")

    lines.append("")
    lines.append("<i>Digite <b>/relatorio</b> a qualquer momento para atualizar este resumo.</i>")

    # Monta respeitando o limite de 4096 chars do Telegram SEM nunca cortar tag HTML ao meio
    safe_lines: List[str] = []
    total_len = 0
    for ln in lines:
        if total_len + len(ln) + 1 > 3800:
            safe_lines.append("<i>... (resumo condensado pelo limite do Telegram)</i>")
            break
        safe_lines.append(ln)
        total_len += len(ln) + 1
    return "\n".join(safe_lines).strip()
