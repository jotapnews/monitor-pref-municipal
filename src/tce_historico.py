"""Historico oficial do TCE-SP (desde jan/2025) guardado em cache no state.json.

- Pagamentos feitos DIRETAMENTE no nome do Prefeito, Vice, Ex-Prefeito e Vereadores
  (diarias, adiantamentos, reembolsos etc. — o TCE nao informa o motivo).
  So conta quando o nome do favorecido e IDENTICO ao nome completo cadastrado,
  para nunca confundir com empresas/parentes de mesmo sobrenome.
- Gastos da Prefeitura/Camara com alimentacao, hospedagem, viagem e combustivel,
  pelo nome do fornecedor (o dado oficial nao diz quem consumiu).
Tudo vem da API oficial: https://transparencia.tce.sp.gov.br/apis
"""
import hashlib
import json
import re
import unicodedata
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

TZ_SP = timezone(timedelta(hours=-3))
HEADERS = {"User-Agent": "Mozilla/5.0 MonitoramentoJP/2.0"}
API = "https://transparencia.tce.sp.gov.br/api/json/despesas/{slug}/{y}/{m}"
PORTAL = "https://transparencia.tce.sp.gov.br/municipio/{slug}"
INICIO = (2025, 1)  # inicio do mandato atual (eleicao de 2024)

CATEGORIAS: Dict[str, Tuple[str, List[str]]] = {
    "alimentacao": ("🍽️ Restaurantes / lanches / refeições",
                    ["RESTAURANTE", "LANCHONETE", "CHURRASC", "PIZZ", "BUFFET", "LANCHES",
                     "REFEICO", "REFEICAO", "PADARIA", "CHOPERIA", "CHOPPERIA", "SORVETERIA"]),
    "hospedagem": ("🏨 Hotéis / pousadas", ["HOTEL", "POUSADA", "HOSPEDAGE", "HOSTEL", "FLAT "]),
    "viagem": ("✈️ Turismo / passagens / locação de veículos",
               ["TURISMO", "VIAGENS", "VIAGEM", "PASSAGE", "LOCADORA", "LOCACAO DE VEIC",
                "RENT A CAR", "VIACAO", "RODOVIARI", "AEREA", "AEREAS"]),
    "combustivel": ("⛽ Postos / combustível", ["AUTO POSTO", "POSTO ", "COMBUSTIV", "PETROLEO"]),
}


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", re.sub(r"[^A-Za-z0-9 ]", " ", s)).strip().upper()


def _val(s: Any) -> float:
    try:
        return float(str(s or "0").replace(".", "").replace(",", "."))
    except Exception:
        return 0.0


def fmt_brl(v: float) -> str:
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _parse_dt(s: str) -> Optional[datetime]:
    try:
        return datetime.strptime(str(s).strip(), "%d/%m/%Y").replace(tzinfo=TZ_SP)
    except Exception:
        return None


def _orgao_curto(orgao: str) -> str:
    n = _norm(orgao)
    if "CAMARA" in n:
        return "Câmara"
    if "PREFEITURA" in n:
        return "Prefeitura"
    return orgao.title()


def watched_people(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Pessoas monitoradas: nome completo oficial (entre parenteses no config) + aliases longos."""
    out: List[Dict[str, Any]] = []
    pol = cfg.get("politicos_junqueiropolis", {})
    for group in ("executivo", "vereadores"):
        for p in pol.get(group, []):
            destaque = str(p.get("nome_destaque", ""))
            m = re.search(r"\(([^)]+)\)", destaque)
            principal = (m.group(1) if m else destaque).strip()
            nomes = {_norm(principal)}
            for extra in p.get("nomes_oficiais", []) or []:
                nomes.add(_norm(extra))
            out.append({
                "destaque": destaque,
                "cargo": p.get("cargo", "VEREADOR" if group == "vereadores" else "EXECUTIVO"),
                "nomes": sorted(n for n in nomes if len(n.split()) >= 2),
            })
    return out


def _fetch_month(slug: str, y: int, m: int) -> List[Dict[str, Any]]:
    req = urllib.request.Request(API.format(slug=slug, y=y, m=m), headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read().decode("utf-8", errors="replace")
    data = json.loads(raw)
    return data if isinstance(data, list) else []


def _summarize(rows: List[Dict[str, Any]], people: List[Dict[str, Any]], ref: str = "") -> Dict[str, Any]:
    name_to_person = {n: p["destaque"] for p in people for n in p["nomes"]}
    pessoas: Dict[str, List[Dict[str, Any]]] = {}
    cats: Dict[str, List[Dict[str, Any]]] = {k: [] for k in CATEGORIAS}
    for r in rows:
        if _norm(r.get("evento", "")) != "VALOR PAGO":
            continue
        forn = str(r.get("nm_fornecedor", "")).strip()
        nf = _norm(forn)
        reg = {
            "dt": str(r.get("dt_emissao_despesa", "")).strip(),
            "vl": round(_val(r.get("vl_despesa")), 2),
            "emp": str(r.get("nr_empenho", "")).strip(),
            "org": _orgao_curto(str(r.get("orgao", ""))),
            "forn": forn,
            "ref": ref,  # mes em que o TCE-SP registrou o pagamento (AAAA-MM)
        }
        if nf in name_to_person:
            pessoas.setdefault(name_to_person[nf], []).append(reg)
        if nf.startswith("FOLHA DE PAGAMENTO"):
            continue
        for key, (_, kws) in CATEGORIAS.items():
            if any(k in nf + " " for k in kws):
                cats[key].append(reg)
                break
    # Visao geral do mes (para o dossie responder na hora, sem consultar o TCE ao vivo)
    total_pago = total_emp = 0.0
    por_forn: Dict[str, Dict[str, Any]] = {}
    maiores: List[Dict[str, Any]] = []
    for r in rows:
        if "PREFEITURA" not in _norm(r.get("orgao", "")):
            continue  # visao geral = so Prefeitura (Camara aparece nos pagamentos por pessoa)
        ev = _norm(r.get("evento", ""))
        v = _val(r.get("vl_despesa"))
        if ev == "EMPENHADO":
            total_emp += v
        elif ev == "VALOR PAGO":
            total_pago += v
            forn = str(r.get("nm_fornecedor", "")).strip()
            f = por_forn.setdefault(forn, {"nome": forn, "vl": 0.0, "qtd": 0, "ultimo": ""})
            f["vl"] = round(f["vl"] + v, 2)
            f["qtd"] += 1
            dt = str(r.get("dt_emissao_despesa", "")).strip()
            d_new, d_old = _parse_dt(dt), _parse_dt(f["ultimo"])
            if d_new and (not d_old or d_new > d_old):
                f["ultimo"] = dt
            maiores.append({"vl": round(v, 2), "forn": forn, "dt": dt,
                            "emp": str(r.get("nr_empenho", "")).strip(),
                            "org": _orgao_curto(str(r.get("orgao", "")))})
    maiores.sort(key=lambda x: x["vl"], reverse=True)
    # Fornecedores com R$ 20 mil+ no mes: total, qtd de pagamentos, qtd de pagamentos ate R$ 8 mil (p/ alertas)
    fornecedores = {}
    for r in rows:
        if _norm(r.get("evento", "")) != "VALOR PAGO" or "PREFEITURA" not in _norm(r.get("orgao", "")):
            continue
        nm = str(r.get("nm_fornecedor", "")).strip()
        v = _val(r.get("vl_despesa"))
        f = fornecedores.setdefault(nm, [0.0, 0, 0])
        f[0] = round(f[0] + v, 2)
        f[1] += 1
        f[2] += 1 if 0 < v <= 8000 else 0
    fornecedores = {k: v for k, v in fornecedores.items() if v[0] >= 20000}
    geral = {
        "total_pago": round(total_pago, 2),
        "total_empenhado": round(total_emp, 2),
        "top": sorted(por_forn.values(), key=lambda x: x["vl"], reverse=True)[:8],
        "maiores": maiores[:5],
    }
    return {"pessoas": pessoas, "cats": cats, "geral": geral, "fornecedores": fornecedores}


def _months_until_now() -> List[Tuple[int, int]]:
    now = datetime.now(TZ_SP)
    y, m = INICIO
    out = []
    while (y, m) <= (now.year, now.month):
        out.append((y, m))
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def refresh_history(cfg: Dict[str, Any], state: Dict[str, Any], slug: str = "junqueiropolis",
                    max_fetch: int = 30) -> List[Dict[str, Any]]:
    """Atualiza o cache mes a mes. Meses fechados ha mais de 2 meses nao mudam (baixa 1 vez);
    os ultimos 2 meses sao reconsultados a cada 3 horas. Devolve pagamentos NOVOS no nome
    de politicos (so de meses que ja estavam no cache — o historico antigo nao vira alerta)."""
    people = watched_people(cfg)
    hist = state.setdefault("tce_hist", {})
    now = datetime.now(TZ_SP)
    # O TCE-SP as vezes nao responde aos servidores do GitHub (EUA): espera 20 min antes de tentar de novo
    try:
        if now < datetime.fromisoformat(state.get("tce_hist_pausa_ate", "")):
            return []
    except Exception:
        pass
    months = _months_until_now()
    recent = set(months[-2:])
    novos: List[Dict[str, Any]] = []
    fetched = 0
    for (y, m) in months:
        key = f"{y}-{m:02d}"
        entry = hist.get(key)
        stale = False
        if entry and (y, m) in recent:
            try:
                last = datetime.fromisoformat(entry.get("fetched_at", ""))
                stale = (now - last) > timedelta(hours=3)
            except Exception:
                stale = True
        if entry and entry.get("linhas") and "fornecedores" not in entry:
            stale = True  # cache antigo sem o detalhe por fornecedor: baixa de novo
        if entry and not stale:
            continue
        if fetched >= max_fetch:
            break
        try:
            rows = _fetch_month(slug, y, m)
        except Exception as e:
            print(f"[tce_hist] {key}: TCE-SP nao respondeu ({e}); nova tentativa em 20 min")
            state["tce_hist_pausa_ate"] = (now + timedelta(minutes=20)).isoformat(timespec="seconds")
            break
        fetched += 1
        summ = _summarize(rows, people, ref=key)
        if entry:  # mes ja conhecido: o que nao existia antes e NOVO
            antigos = {json.dumps(x, sort_keys=True) for regs in entry.get("pessoas", {}).values() for x in regs}
            for nome, regs in summ["pessoas"].items():
                for x in regs:
                    if json.dumps(x, sort_keys=True) not in antigos:
                        novos.append({"pessoa": nome, **x})
        summ["fetched_at"] = now.isoformat(timespec="seconds")
        summ["linhas"] = len(rows)
        hist[key] = summ
    if fetched:
        print(f"[tce_hist] {fetched} mes(es) atualizados do TCE-SP; {len(novos)} pagamento(s) novo(s) em nome de politicos")
    return novos


def _quando(dt_s: str) -> str:
    d = _parse_dt(dt_s)
    if not d:
        return dt_s
    dias = (datetime.now(TZ_SP).date() - d.date()).days
    txt = f"{dt_s} (há {dias} dia{'s' if dias != 1 else ''})" if dias > 0 else f"{dt_s} (hoje)"
    if d.weekday() >= 5:
        txt += " ⚠️ FINAL DE SEMANA"
    return txt


def payments_to_items(novos: List[Dict[str, Any]], slug: str = "junqueiropolis") -> List[Dict[str, Any]]:
    """Transforma pagamentos novos em cards da fila de aprovacao."""
    items = []
    for p in novos:
        hid = hashlib.sha1(json.dumps(p, sort_keys=True).encode()).hexdigest()[:12]
        items.append({
            "id": f"tcep_{hid}",
            "priority": 2,
            "etiqueta": f"JUNQUEIRÓPOLIS — 💸 PAGAMENTO NO NOME DE POLÍTICO ({p['org'].upper()})",
            "tag_header": "🟢 [JUNQUEIRÓPOLIS] 💸 PAGAMENTO OFICIAL NO NOME DE POLÍTICO (TCE-SP)",
            "titulo": (f"{p['pessoa']} recebeu {fmt_brl(p['vl'])} da {p['org']}" if p["vl"] >= 0
                       else f"Estorno/anulação de {fmt_brl(-p['vl'])} no nome de {p['pessoa']} ({p['org']})"),
            "resumo": (
                f"• Favorecido (nome oficial no TCE-SP): {p['forn']}\n"
                f"• Valor: {fmt_brl(abs(p['vl']))}{' (ESTORNO)' if p['vl'] < 0 else ''} | Empenho nº {p['emp']}\n"
                f"• {_ref_fmt(p).capitalize()} | data registrada: {_quando(p['dt'])}\n"
                "• O TCE-SP não informa o motivo (diária, adiantamento, reembolso ou serviço) nem o CPF completo. "
                "Confira o empenho no portal oficial antes de publicar (pode haver homônimo)."
            ),
            "fonte": "TCE-SP — Portal da Transparência Municipal (API oficial)",
            "link": PORTAL.format(slug=slug),
            "data_dado": p["dt"],
            "aviso": "Só publica após sua aprovação.",
        })
    return items


def _all_regs(state: Dict[str, Any], kind: str, key: str) -> List[Dict[str, Any]]:
    regs: List[Dict[str, Any]] = []
    for mes in state.get("tce_hist", {}).values():
        regs.extend(mes.get(kind, {}).get(key, []))
    regs.sort(key=lambda x: (_parse_dt(x["dt"]) or datetime.min.replace(tzinfo=TZ_SP)), reverse=True)
    return regs


def _period_totals(regs: List[Dict[str, Any]]) -> Tuple[float, float, float]:
    now = datetime.now(TZ_SP)
    t7 = t30 = tt = 0.0
    for r in regs:
        d = _parse_dt(r["dt"])
        tt += r["vl"]
        if d and (now - d).days <= 30:
            t30 += r["vl"]
        if d and (now - d).days <= 7:
            t7 += r["vl"]
    return t7, t30, tt


def _cache_range(state: Dict[str, Any]) -> str:
    hist = state.get("tce_hist", {})
    keys = sorted(k for k, v in hist.items() if v.get("linhas"))
    if not keys:
        return ""
    a, b = keys[0].split("-"), keys[-1].split("-")
    txt = f"{a[1]}/{a[0]} a {b[1]}/{b[0]}"
    faltam = sorted(k for k, v in hist.items() if not v.get("linhas") and k > keys[-1])
    if faltam:
        txt += "; " + ", ".join(f"{k[5:]}/{k[:4]}" for k in faltam) + " ainda não publicado(s) pelo TCE"
    return txt


def _ref_fmt(r: Dict[str, Any]) -> str:
    ref = r.get("ref", "")
    return f"pago em {ref[5:]}/{ref[:4]}" if len(ref) == 7 else "pago"


def person_section(state: Dict[str, Any], destaque: str, slug: str = "junqueiropolis") -> List[str]:
    """Linhas (HTML) com os pagamentos oficiais no nome da pessoa."""
    from html import escape
    if not state.get("tce_hist"):
        return ["<b>💸 PAGAMENTOS NO NOME DELE (TCE-SP)</b>",
                "Histórico oficial ainda sendo carregado — disponível no próximo ciclo (até 5 min).", ""]
    regs = _all_regs(state, "pessoas", destaque)
    out = [f"<b>💸 PAGAMENTOS OFICIAIS NO NOME DELE (TCE-SP, {_cache_range(state)})</b>"]
    if not regs:
        out.append("Nenhum pagamento direto no nome dele encontrado no TCE-SP nesse período "
                   "(salário entra como folha de pagamento e não aparece aqui).")
    else:
        pagos = [r for r in regs if r["vl"] > 0]
        estornos = [r for r in regs if r["vl"] < 0]
        t7, t30, _ = _period_totals(pagos)
        total_pago = sum(r["vl"] for r in pagos)
        total_est = -sum(r["vl"] for r in estornos)
        out.append(f"Total pago: <b>{fmt_brl(total_pago)}</b> em {len(pagos)} pagamento(s)"
                   + (f" | Estornado/anulado: <b>{fmt_brl(total_est)}</b> | Líquido: <b>{fmt_brl(total_pago - total_est)}</b>"
                      if estornos else ""))
        out.append(f"Últimos 7 dias: <b>{fmt_brl(t7)}</b> | Últimos 30 dias: <b>{fmt_brl(t30)}</b>")
        for r in regs[:8]:
            tipo = "↩️ ESTORNO" if r["vl"] < 0 else "💸"
            out.append(f"• {tipo} <b>{fmt_brl(abs(r['vl']))}</b> pela {escape(r['org'])} — {_ref_fmt(r)} "
                       f"(data registrada {_quando(r['dt'])}; empenho {escape(r['emp'])})")
        out.append("<i>O TCE-SP não informa o motivo (pode ser diária, adiantamento, reembolso ou serviço) nem o CPF completo: "
                   "o nome bate exatamente, mas confira pelo nº do empenho antes de publicar (pode haver homônimo).</i>")
    out.append(f"Conferir no TCE-SP: {PORTAL.format(slug=slug)}")
    out.append("")
    return out


def categories_section(state: Dict[str, Any], slug: str = "junqueiropolis") -> List[str]:
    """Gastos com alimentacao, hospedagem, viagem e combustivel (Prefeitura + Camara)."""
    from html import escape
    if not state.get("tce_hist"):
        return []
    out = [f"<b>🧾 GASTOS COM COMIDA, HOTEL, VIAGEM E COMBUSTÍVEL (TCE-SP, {_cache_range(state)})</b>"]
    for key, (label, _) in CATEGORIAS.items():
        regs = _all_regs(state, "cats", key)
        if not regs:
            out.append(f"{label}: nenhum pagamento encontrado no TCE-SP")
            continue
        t7, t30, tt = _period_totals(regs)
        por_forn: Dict[str, float] = {}
        for r in regs:
            por_forn[r["forn"]] = por_forn.get(r["forn"], 0.0) + r["vl"]
        top = sorted(por_forn.items(), key=lambda kv: kv[1], reverse=True)[:3]
        out.append(f"{label}: 30 dias <b>{fmt_brl(t30)}</b> | total <b>{fmt_brl(tt)}</b>")
        for nm, v in top:
            out.append(f"   – {escape(nm)}: <b>{fmt_brl(v)}</b>")
        ult = regs[0]
        out.append(f"   Último: {escape(ult['forn'])} <b>{fmt_brl(ult['vl'])}</b> ({escape(ult['org'])}) — "
                   f"{_ref_fmt(ult)}, data registrada {_quando(ult['dt'])}")
    out.append("<i>Gastos da Prefeitura/Câmara inteira com essas empresas, pelo nome do fornecedor. "
               "O dado oficial NÃO diz quem consumiu.</i>")
    out.append(f"Conferir no TCE-SP: {PORTAL.format(slug=slug)}")
    out.append("")
    return out


def latest_overview(state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Visao geral do mes mais recente ja publicado pelo TCE-SP (do cache)."""
    hist = state.get("tce_hist", {})
    for key in sorted(hist.keys(), reverse=True):
        g = hist[key].get("geral")
        if hist[key].get("linhas") and g:
            return {"ref": key, "fetched_at": hist[key].get("fetched_at", ""), **g}
    return None


def overview_section(state: Dict[str, Any], slug: str = "junqueiropolis") -> List[str]:
    from html import escape
    ov = latest_overview(state)
    if not ov:
        return []
    mes = f"{ov['ref'][5:]}/{ov['ref'][:4]}"
    try:
        atual = datetime.fromisoformat(ov["fetched_at"]).strftime("%d/%m/%Y %H:%M")
    except Exception:
        atual = ""
    out = [f"<b>💰 GASTOS OFICIAIS DA PREFEITURA (TCE-SP — pagos em {mes}, mês mais recente publicado)</b>"]
    if atual:
        out.append(f"<i>Dados consultados no TCE-SP em {atual}.</i>")
    out.append(f"Total PAGO: <b>{fmt_brl(ov['total_pago'])}</b> | Total EMPENHADO: <b>{fmt_brl(ov['total_empenhado'])}</b>")
    for i, f in enumerate(ov["top"][:5], 1):
        quando = f"último registro em {_quando(f['ultimo'])}" if f.get("ultimo") else ""
        out.append(f"{i}. <b>{escape(f['nome'])}</b>: <b>{fmt_brl(f['vl'])}</b>\n   📅 {f['qtd']} pagamento(s) — {quando}")
    if ov.get("maiores"):
        out.append("<b>Maiores pagamentos individuais:</b>")
        for m in ov["maiores"][:3]:
            out.append(f"• {_quando(m['dt'])} — <b>{fmt_brl(m['vl'])}</b> para {escape(m['forn'])} "
                       f"({escape(m['org'])}, empenho {escape(m['emp'])})")
    out.append(f"Conferir no TCE-SP: {PORTAL.format(slug=slug)}")
    out.append("")
    return out
