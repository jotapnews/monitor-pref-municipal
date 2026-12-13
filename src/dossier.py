import html
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from collectors import (
    _extract_portal_news,
    abs_url,
    clean_html,
    detect_destaque_junqueiropolis,
    fetch_text,
    fmt_brl,
    fmt_dt,
    norm_text,
    now_sp,
    parse_brl,
    simplificar_juridiques,
)
from tcesp import summarize_prefeitura_gastos
from tce_historico import categories_section, overview_section, person_section

TZ_SP = timezone(timedelta(hours=-3))
BRL_RE = re.compile(r"(~?R\$\s*[\d\.]+,\d{2}(?:/(?:mês|dia))?)")


def _esc(text: str) -> str:
    return html.escape(str(text or ""), quote=False)


def _bold_brl(text: str) -> str:
    return BRL_RE.sub(r"<b>\1</b>", _esc(text))


def _resolve_target(cfg: Dict[str, Any], raw_query: str) -> Dict[str, Any]:
    """Identifica se a busca é sobre Dracena, Vereadores (todos), um político cadastrado ou um nome livre."""
    q_clean = raw_query.strip()
    nq = norm_text(q_clean)

    # 1) Cidade Dracena
    if nq in ("dracena", "prefeito dracena", "prefeitura dracena", "cidade dracena"):
        return {
            "tipo": "cidade_dracena",
            "titulo": "🔵 [DRACENA] — Dossiê da Cidade",
            "search_terms": ["dracena"],
            "rss_query": '"Dracena"',
            "profile": None,
        }

    # 2) Todos os vereadores de Junqueirópolis
    if nq in ("vereadores", "vereador", "camara", "vereadores junq", "vereadores junqueiropolis"):
        return {
            "tipo": "todos_vereadores",
            "titulo": "🟢 [JUNQUEIRÓPOLIS] — Dossiê dos 9 Vereadores",
            "search_terms": ["vereador", "vereadores", "camara"],
            "rss_query": '"Junqueirópolis" (vereador OR vereadores OR câmara)',
            "profile": None,
        }

    # 3) Político cadastrado (Executivo ou Vereador de Junqueirópolis)
    pol = cfg.get("politicos_junqueiropolis", {})
    for group_key, default_cargo in (("executivo", "EXECUTIVO"), ("vereadores", "VEREADOR")):
        for p in pol.get(group_key, []):
            aliases = [norm_text(a) for a in p.get("aliases", []) if a.strip()]
            nome_norm = norm_text(p.get("nome_destaque", ""))
            # Match exato, substring em alias ou alias contido na busca (ex: "neto" -> "neto furini")
            matched = (
                nq in nome_norm
                or any(nq == a or (len(nq) >= 4 and nq in a) or (len(a) >= 4 and a in nq) for a in aliases)
            )
            if matched:
                cargo = p.get("cargo", default_cargo)
                terms = list(dict.fromkeys([nome_norm] + [a for a in aliases if a not in ("prefeito", "vice-prefeito", "vice prefeito")]))
                primary_name = p["nome_destaque"].split("(")[0].strip()
                return {
                    "tipo": "politico",
                    "cargo": cargo,
                    "titulo": f"🟢 [JUNQUEIRÓPOLIS] 👤 {cargo}: {p['nome_destaque']}",
                    "search_terms": terms,
                    "rss_query": f'"{primary_name}" ("Junqueirópolis" OR "Dracena")',
                    "profile": p,
                }

    # 4) Nome ou assunto específico livre
    return {
        "tipo": "livre",
        "titulo": f"🔍 DOSSIÊ / BUSCA: {q_clean}",
        "search_terms": [nq],
        "rss_query": f'"{q_clean}" ("Junqueirópolis" OR "Dracena")',
        "profile": None,
    }


_DIAS_SEMANA = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]


def _trip_details(url: str, state: Dict[str, Any]) -> Dict[str, Any]:
    """Le a pagina oficial da viagem (ida, volta, valores, integrantes, PDF). Viagem concluida fica em cache."""
    cache = state.setdefault("viagens_cache", {})
    if url in cache:
        return cache[url]
    try:
        pg = fetch_text(url, timeout=12)
    except Exception as e:
        print(f"[dossier:viagem] {url}: {e}")
        return {}
    txt = clean_html(pg)

    def campo(rotulo: str) -> str:
        m = re.search(rotulo + r"\s*(.{0,40}?)(?=\s+(?:Data|Valor|Situa|Integrantes|Local|N[úu]mero)\b|$)", txt, re.I)
        return m.group(1).strip() if m else ""

    def data(rotulo: str) -> str:
        m = re.search(rotulo + r"\s*(\d{2}/\d{2}/\d{4})", txt, re.I)
        return m.group(1) if m else ""

    det = {
        "ida": data("Data da Viagem"),
        "volta": data("Data do Retorno"),
        "requisitado": parse_brl(campo("Valor Requisitado")),
        "utilizado": parse_brl(campo("Valor Utilizado")),
        "devolvido": parse_brl(campo("Valor Devolvido")),
        "situacao": campo("Situação"),
        "integrantes": list(dict.fromkeys(
            clean_html(n) for n in re.findall(r'relv_nome_integrante[^>]*>(.*?)<', pg, re.S | re.I) if clean_html(n))),
        "pdf": "",
    }
    pm = re.search(r'href=["\']([^"\']*/portal/download/relatorio-viagens/[^"\']+)["\']', pg, re.I)
    if pm:
        det["pdf"] = abs_url(url, pm.group(1))
    if "conclu" in det["situacao"].lower():
        cache[url] = det
    return det


def _trip_lines(det: Dict[str, Any], agora: datetime) -> List[str]:
    out: List[str] = []
    try:
        ida = datetime.strptime(det["ida"], "%d/%m/%Y")
        volta = datetime.strptime(det["volta"], "%d/%m/%Y") if det.get("volta") else ida
    except Exception:
        return out
    dur = (volta.date() - ida.date()).days + 1
    ha = (agora.date() - volta.date()).days
    fds = [d for d in (ida + timedelta(days=i) for i in range(dur)) if d.weekday() >= 5]
    ha_txt = "hoje" if ha <= 0 else ("ontem" if ha == 1 else f"há {ha} dias")
    linha = (f"  🗓️ {det['ida']} ({_DIAS_SEMANA[ida.weekday()]}) → {det.get('volta') or det['ida']} "
             f"({_DIAS_SEMANA[volta.weekday()]}) = <b>{dur} dia{'s' if dur != 1 else ''}</b> | voltou {ha_txt}")
    if fds:
        linha += f" | ⚠️ <b>FIM DE SEMANA</b> ({', '.join(d.strftime('%d/%m') for d in fds)})"
    out.append(linha)
    if det.get("integrantes"):
        out.append(f"  👤 Quem foi: <b>{_esc(', '.join(det['integrantes']))}</b>")
    if det.get("utilizado"):
        v = f"  💰 Gastou <b>{_esc(fmt_brl(det['utilizado']))}</b>"
        if det.get("requisitado"):
            v += f" (pediu {_esc(fmt_brl(det['requisitado']))}"
            v += f", devolveu {_esc(fmt_brl(det['devolvido']))})" if det.get("devolvido") else ")"
        if dur:
            v += f" ≈ {_esc(fmt_brl(det['utilizado'] / dur))}/dia"
        out.append(v)
    return out


def _matches_any(text: str, terms: List[str]) -> bool:
    nt = norm_text(text)
    return any(t and t in nt for t in terms)


def build_dossier(cfg: Dict[str, Any], state: Dict[str, Any], raw_query: str) -> str:
    target = _resolve_target(cfg, raw_query)
    terms = target["search_terms"]
    junq = cfg.get("cidades", {}).get("junqueiropolis", {})
    drac = cfg.get("cidades", {}).get("dracena", {})
    agora = now_sp()

    lines: List[str] = [
        f"<b>📁 CAPIVARA / DOSSIÊ — {_esc(target['titulo'])}</b>",
        f"<b>Consultado em:</b> {_esc(fmt_dt(agora))}",
        "",
    ]

    # 1) Perfil + Links Oficiais / Redes (se político cadastrado)
    prof = target.get("profile")
    if prof:
        lines.append("<b>🔗 PERFIL E LINKS OFICIAIS</b>")
        if prof.get("url_camara"):
            lines.append(f"• Página oficial na Câmara: {_esc(prof['url_camara'])}")
        if prof.get("cargo") in ("PREFEITO", "VICE-PREFEITO"):
            lines.append(f"• Transparência / Gastos Prefeitura: {_esc(junq.get('transparencia_prefeitura_url', ''))}")
        if prof.get("instagram"):
            lines.append(f"• Instagram: {_esc(prof['instagram'])}")
        if prof.get("facebook"):
            lines.append(f"• Facebook: {_esc(prof['facebook'])}")
        for extra in prof.get("outras_redes", []) or []:
            lines.append(f"• {_esc(extra)}")
        lines.append("")

    # 1B) Gastos oficiais da Prefeitura no TCE-SP (quando pedir sobre Prefeito/Neto, gastos ou empresa específica)
    is_pref_query = bool(prof and prof.get("cargo") in ("PREFEITO", "VICE-PREFEITO"))
    if is_pref_query or target["tipo"] == "livre" or norm_text(raw_query) in ("gastos", "gastos prefeito", "despesas"):
        forn_filter = "" if (is_pref_query or norm_text(raw_query) in ("gastos", "gastos prefeito", "despesas")) else raw_query.strip()
        cached = [] if forn_filter else overview_section(state)
        tce = None if cached else summarize_prefeitura_gastos("junqueiropolis", orgao_filter="PREFEITURA", fornecedor_query=forn_filter)
        lines.extend(cached)
        if tce and (tce["total_pago"] > 0 or tce["total_empenhado"] > 0):
            lines.append(f"<b>💰 GASTOS OFICIAIS DA PREFEITURA (TCE-SP — {_esc(tce['mes_nome'])}/{tce['ano']})</b>")
            if tce.get("periodo_pagamentos"):
                lines.append(f"📅 Pagos em <b>{_esc(tce['mes_nome'])}/{tce['ano']}</b> — mês mais recente que o TCE-SP já publicou "
                             f"(datas registradas entre {_esc(tce['periodo_pagamentos'])})")
            lines.append(
                f"Total PAGO: <b>{_esc(tce['total_pago_fmt'])}</b> | "
                f"Total EMPENHADO: <b>{_esc(tce['total_empenhado_fmt'])}</b>"
            )
            for idx, f in enumerate(tce.get("top_fornecedores_detalhe", [])[:5], 1):
                quando = ""
                if f.get("ultimo"):
                    quando = (f"\n   📅 {f['qtd']} pagamento(s) — último registro em {_esc(f['ultimo'])}"
                              if f["qtd"] > 1 else f"\n   📅 Registrado em {_esc(f['ultimo'])}")
                lines.append(f"{idx}. <b>{_esc(f['nome'])}</b>: <b>{_esc(f['valor_fmt'])}</b>{quando}")
            maiores = tce.get("maiores_pagamentos", [])[:3]
            if maiores:
                lines.append("<b>Maiores pagamentos individuais:</b>")
                for mp in maiores:
                    lines.append(f"• {_esc(mp.get('data_dias') or mp['data'])} — <b>{_esc(mp['valor_fmt'])}</b> "
                                 f"para {_esc(mp['fornecedor'])} (empenho {_esc(mp['empenho'])})")
            lines.append(f"Conferir no TCE-SP: {_esc(tce['portal_url'])}")
            lines.append("")

    # 1C) Histórico oficial TCE-SP desde jan/2025 (cache: resposta instantânea)
    if prof:
        lines.extend(person_section(state, prof.get("nome_destaque", "")))
    if is_pref_query or norm_text(raw_query) in ("gastos", "gastos prefeito", "despesas"):
        lines.extend(categories_section(state))

    # 2) Viagens e Gastos na Câmara (exceto se busca for só Dracena)
    if target["tipo"] != "cidade_dracena" and junq.get("relatorio_viagens_url"):
        try:
            rv_url = junq["relatorio_viagens_url"]
            rv_page = fetch_text(rv_url, timeout=16)
            rows = re.findall(r"<tr[^>]*>(.*?)</tr>", rv_page, re.S | re.I)
            matched_trips: List[Tuple[str, str, str, float, str]] = []
            total_val = 0.0
            for row in rows:
                lm = re.search(r'href=["\']([^"\']*/portal/relatorio-viagem/\d+/[^"\']*)["\']', row, re.I)
                if not lm:
                    continue
                t_link = abs_url(rv_url, lm.group(1))
                cells = [clean_html(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)]
                r_txt = clean_html(row)
                slug = urllib.parse.unquote(t_link).replace("-", " ").replace("/", " ")
                haystack = slug + " " + r_txt
                matched = target["tipo"] == "todos_vereadores" or _matches_any(haystack, terms)
                if not matched and target["tipo"] == "politico":
                    # o link nem sempre tem o nome: confere os integrantes oficiais da viagem
                    det_m = _trip_details(t_link, state)
                    matched = _matches_any(" ".join(det_m.get("integrantes", [])), terms)
                if matched:
                    val = parse_brl(cells[3] if len(cells) > 3 else r_txt)
                    total_val += val
                    matched_trips.append((
                        cells[0] if len(cells) > 0 else "Viagem",
                        cells[1] if len(cells) > 1 else "",
                        cells[2] if len(cells) > 2 else "",
                        val,
                        t_link,
                    ))
            if matched_trips:
                inicio_mandato = datetime(2025, 1, 1, tzinfo=TZ_SP)
                dias = max(1, (agora - inicio_mandato).days)
                meses = max(1.0, dias / 30.44)
                lines.append("<b>✈️ VIAGENS E GASTOS OFICIAIS (CÂMARA)</b>")
                lines.append(
                    f"Encontradas <b>{len(matched_trips)}</b> viagem(ns) | Total: <b>{_esc(fmt_brl(total_val))}</b> "
                    f"(<b>~{_esc(fmt_brl(total_val / meses))}/mês</b> | <b>~{_esc(fmt_brl(total_val / dias))}/dia</b>)"
                )
                for num, dt_v, loc, val, lnk in matched_trips[:6]:
                    lines.append(f"• <b>{_esc(num)}</b> — {_esc(loc)} — <b>{_esc(fmt_brl(val))}</b>")
                    det = _trip_details(lnk, state)
                    extra = _trip_lines(det, agora) if det else []
                    if extra:
                        lines.extend(extra)
                    else:
                        lines.append(f"  🗓️ Saída: {_esc(dt_v)}")
                    links_txt = f'  🔗 <a href="{_esc(lnk)}">Abrir relatório oficial</a>'
                    if det.get("pdf"):
                        links_txt += f' | 📥 <a href="{_esc(det["pdf"])}">Baixar PDF</a>'
                    lines.append(links_txt)
                lines.append("")
        except Exception as e:
            print(f"[dossier:viagens] Erro: {e}")

    # 3) Últimos Atos e Leis da Câmara de Junqueirópolis (categorias 69 e 74)
    if target["tipo"] != "cidade_dracena":
        found_laws: List[str] = []
        for entry in junq.get("leis_decretos_urls", []):
            try:
                pg = fetch_text(entry["url"], timeout=16)
                for href, raw_inner in re.findall(
                    r'<a[^>]+href=["\'](/portal/download/legislacao/[^"\']+)["\'][^>]*>(.*?)</a>',
                    pg,
                    re.S | re.I,
                ):
                    txt = clean_html(raw_inner)
                    if target["tipo"] == "todos_vereadores" or _matches_any(txt, terms):
                        dm = re.search(r"Data:\s*(\d{2}/\d{2}/\d{4})", txt)
                        dt_s = dm.group(1) if dm else ""
                        if not dt_s or len(txt) < 25:
                            continue  # link "Baixar" solto, sem titulo/data
                        lnk = abs_url(entry["url"], href)
                        simples = simplificar_juridiques(txt)
                        found_laws.append(
                            f"• <b>{_esc(dt_s)}</b> — {_esc(simples)}\n  {_esc(txt[:140])}...\n  {_esc(lnk)}"
                        )
                        if len(found_laws) >= 3:
                            break
            except Exception:
                continue
            if len(found_laws) >= 3:
                break
        if found_laws:
            lines.append("<b>⚖️ ÚLTIMOS ATOS E LEIS (RESUMO SIMPLES)</b>")
            lines.extend(found_laws)
            lines.append("")

    # 4) Últimas Publicações nos Portais Oficiais (Prefeitura / Câmara)
    portal_hits: List[str] = []
    portals = []
    if target["tipo"] == "cidade_dracena":
        portals = [
            ("Prefeitura de Dracena", drac.get("noticias_prefeitura_url")),
        ]
    else:
        portals = [
            ("Prefeitura de Junqueirópolis", junq.get("noticias_prefeitura_url")),
            ("Câmara de Junqueirópolis", junq.get("noticias_camara_url")),
            ("Prefeitura de Dracena", drac.get("noticias_prefeitura_url")),
        ]
    for pname, purl in portals:
        if not purl:
            continue
        try:
            for n in _extract_portal_news(purl, max_items=10):
                if target["tipo"] in ("cidade_dracena", "todos_vereadores") or _matches_any(n["titulo"], terms):
                    portal_hits.append(f"• <b>{_esc(pname)}</b> ({_esc(n['data'])}): {_bold_brl(n['titulo'][:120])}\n  {_esc(n['link'])}")
                    if len(portal_hits) >= 4:
                        break
        except Exception:
            continue
        if len(portal_hits) >= 4:
            break
    if portal_hits:
        lines.append("<b>🏛️ ÚLTIMAS PUBLICAÇÕES OFICIAIS</b>")
        lines.extend(portal_hits)
        lines.append("")

    # 5) (Removido) Google News: trazia sites nao oficiais e homonimos. So fontes oficiais.

    # 6) Histórico já coletado na fila local (state.json)
    hist_hits: List[str] = []
    for it in reversed(list(state.get("queue", {}).values())):
        blob = f"{it.get('etiqueta', '')} {it.get('titulo', '')} {it.get('resumo', '')}"
        if _matches_any(blob, terms):
            hist_hits.append(f"• <b>{_esc(it.get('etiqueta', ''))}</b> ({_esc(it.get('data_dado', ''))}): {_esc(it.get('titulo', '')[:95])}")
            if len(hist_hits) >= 3:
                break
    if hist_hits:
        lines.append("<b>🗂️ NO HISTÓRICO DO MONITORAMENTO JP</b>")
        lines.extend(hist_hits)
        lines.append("")

    if len(lines) <= 4:
        lines.append("Nenhum registro recente encontrado nos portais oficiais para esse termo.")
        lines.append("")

    lines.append("<i>Sempre confira os links oficiais acima para evitar falso positivo. Nada publica sem sua aprovação.</i>")

    full_text = "\n".join(lines).strip()
    # Texto longo e dividido em varias mensagens no envio (telegram_api), sem cortar nada
    return full_text


def extract_natural_query(cfg: Dict[str, Any], text: str) -> Optional[str]:
    """
    Permite ao administrador digitar /buscar <nome>, /capivara <nome>, /dossie <nome>,
    OU simplesmente digitar no grupo o nome do político/cidade (ex: 'neto', 'batata', 'dracena', 'vereadores').
    """
    t = (text or "").strip()
    if not t:
        return None

    # Comandos explícitos
    for cmd in ("/buscar ", "/capivara ", "/dossie ", "/dossiê "):
        if t.lower().startswith(cmd):
            return t[len(cmd):].strip()

    # Ignora outros comandos /...
    if t.startswith("/"):
        return None

    # Frases curtas naturais (ex: "sobre neto", "capivara do batata", "neto", "dracena", "vereadores")
    if len(t) > 60:
        return None

    cleaned = re.sub(
        r"^(?:me\s+manda|manda|quero|fala|busca|buscar|pesquisa|capivara|dossi[êe]|sobre)\s+(?:do|da|de|os|as|o|a)?\s*",
        "",
        t,
        flags=re.I,
    ).strip(" ?!.")
    if not cleaned:
        return None

    nc = norm_text(cleaned)
    # Se começar com palavra-gatilho explícita ("capivara ...", "sobre ...") aceita qualquer nome
    if re.match(r"^(?:capivara|dossi[êe]|sobre|buscar)\b", t, re.I):
        return cleaned

    # Caso contrário, dispara se bater com Dracena, Vereadores, gastos ou algum político cadastrado
    if nc in ("dracena", "vereadores", "vereador", "camara", "neto", "prefeito", "gastos", "gastos prefeito", "despesas"):
        return cleaned

    pol = cfg.get("politicos_junqueiropolis", {})
    for group_key in ("executivo", "vereadores"):
        for p in pol.get(group_key, []):
            aliases = [norm_text(a) for a in p.get("aliases", []) if a.strip()]
            nome_norm = norm_text(p.get("nome_destaque", ""))
            if len(nc) >= 4 and (nc in nome_norm or any(nc in a or a in nc for a in aliases)):
                return cleaned
    return None
