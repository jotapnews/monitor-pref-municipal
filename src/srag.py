"""🦠 COVID e síndrome respiratória grave por cidade (dados oficiais do SUS: base SRAG 'banco vivo', semanal).

Fonte: Portal de Dados Abertos do SUS, conjunto "SRAG 2019 a 2026" (SIVEP-Gripe). Arquivo Parquet (~20 MB).
Cada linha é um caso de SRAG (internação/caso grave) com a cidade de RESIDÊNCIA (código IBGE de 6 dígitos).
Atenção (honestidade): a base tem casos GRAVES notificados, não todos os casos leves. As últimas ~2 semanas
ainda estão incompletas (o próprio SUS atualiza depois).
"""
import io
import re
import urllib.request
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Optional

PAGINA = "https://dadosabertos.saude.gov.br/dataset/srag-2019-a-2026"
CIDADES = {"352600": "Junqueirópolis", "351440": "Dracena"}  # código IBGE de 6 dígitos (nunca pelo nome!)
CLASSI = {"1": "gripe (influenza)", "2": "outro vírus respiratório", "3": "outro agente", "4": "não especificado",
          "5": "COVID-19"}
MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]
HEADERS = {"User-Agent": "Mozilla/5.0 (MonitoramentoJP)"}


def link_atual() -> Optional[str]:
    req = urllib.request.Request(PAGINA, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=40) as r:
        html = r.read().decode("utf-8", errors="ignore")
    urls = re.findall(r"https://s3[^\"']*?/SRAG/\d{4}/INFLUD\d{2}-\d{2}-\d{2}-\d{4}\.parquet", html)
    if not urls:
        return None
    # o ARQUIVO do ano mais recente (a pasta /SRAG/2026/), e dentro dele a data de extracao mais nova
    return max(set(urls), key=lambda u: (re.search(r"/SRAG/(\d{4})/", u).group(1),)
               + tuple(reversed(re.search(r"(\d{2})-(\d{2})-(\d{4})", u).groups())))


def contar(parquet_bytes: bytes) -> Dict[str, Any]:
    import pyarrow.parquet as pq
    import pyarrow.compute as pc
    t = pq.read_table(io.BytesIO(parquet_bytes), columns=["CO_MUN_RES", "DT_SIN_PRI", "CLASSI_FIN", "EVOLUCAO"])
    mun = t.column("CO_MUN_RES").cast("string")
    out: Dict[str, Any] = {}
    for cod, nome in CIDADES.items():
        sub = t.filter(pc.equal(mun, cod)).to_pylist()
        por_mes: Dict[str, Counter] = {}
        for r in sub:
            dt = r["DT_SIN_PRI"]
            if not dt:
                continue
            m = dt.strftime("%Y-%m")
            c = por_mes.setdefault(m, Counter())
            c["srag"] += 1
            cl = str(r["CLASSI_FIN"]).split(".")[0] if r["CLASSI_FIN"] is not None else ""
            if cl == "5":
                c["covid"] += 1
            if cl == "1":
                c["gripe"] += 1
            if str(r["EVOLUCAO"]) == "2":
                c["obitos"] += 1
                if cl == "5":
                    c["obitos_covid"] += 1
        out[cod] = {"nome": nome, "meses": {m: dict(c) for m, c in sorted(por_mes.items())}}
    return out


def _mes_txt(m: str) -> str:
    return f"{MESES[int(m[5:]) - 1]}/{m[:4]}"


def montar_card(dados: Dict[str, Any], arquivo: str, agora: datetime) -> Dict[str, Any]:
    from datetime import timedelta
    mes = agora.strftime("%Y-%m")
    ant = (agora.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")             # ultimo mes completo
    ant2 = (datetime.strptime(ant + "-01", "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m")
    linhas = []
    for cod, d in dados.items():
        ms = d["meses"]
        a, b, c = ms.get(mes, {}), ms.get(ant, {}), ms.get(ant2, {})
        ano = [v for k, v in ms.items() if k.startswith(ant[:4]) and k <= ant]
        meses_ano = int(ant[5:]) if ant[:4] == mes[:4] else 12
        tot_covid = sum(v.get("covid", 0) for v in ano)
        media = tot_covid / max(1, meses_ano)
        tot_srag = sum(v.get("srag", 0) for v in ano)
        tot_ob = sum(v.get("obitos_covid", 0) for v in ano)
        var = b.get("covid", 0) - c.get("covid", 0)
        seta = "📈 subiu" if var > 0 else "📉 caiu" if var < 0 else "➡️ igual"
        alerta = ""
        if b.get("covid", 0) >= 2 and b.get("covid", 0) > 2 * max(media, 0.5):
            media_txt = f"{media:.1f}".replace(".", ",")
            alerta = (f"\n⚠️ {_mes_txt(ant)} ficou ACIMA do padrão do ano ({b.get('covid', 0)} contra média de "
                      f"{media_txt}/mês). Se continuar subindo, redobre os cuidados.")
        linhas.append(
            f"<b>{d['nome']}</b>\n"
            f"• {_mes_txt(ant)}: {b.get('covid', 0)} caso(s) grave(s) de COVID, {b.get('srag', 0)} de síndrome "
            f"respiratória grave no total, {b.get('obitos', 0)} óbito(s)\n"
            f"• {_mes_txt(ant2)}: {c.get('covid', 0)} de COVID, {c.get('srag', 0)} no total, "
            f"{c.get('obitos', 0)} óbito(s)\n"
            f"• {_mes_txt(ant)} contra {_mes_txt(ant2)}: {seta} ({var:+d} de COVID)\n"
            f"• {_mes_txt(mes)} até agora (dados ainda chegando): {a.get('covid', 0)} de COVID, {a.get('srag', 0)} no total\n"
            f"• Em {ant[:4]}: {tot_covid} de COVID ({tot_ob} óbito(s) por COVID), {tot_srag} casos graves no total"
            + alerta)
    data_arq = re.search(r"(\d{2})-(\d{2})-(\d{4})", arquivo)
    data_txt = f"{data_arq.group(1)}/{data_arq.group(2)}/{data_arq.group(3)}" if data_arq else ""
    return {
        "id": "srag_" + (data_arq.group(0) if data_arq else agora.strftime("%Y%m%d")),
        "priority": 2,
        "etiqueta": "🦠 COVID / SÍNDROME RESPIRATÓRIA GRAVE — DADOS DO SUS",
        "tag_header": "🦠 COVID E SÍNDROME RESPIRATÓRIA GRAVE — JUNQUEIRÓPOLIS E DRACENA (SUS)",
        "titulo": f"Casos graves de COVID e síndrome respiratória — base do SUS de {data_txt}",
        "resumo": ("\n\n".join(linhas)
                   + "\n\nℹ️ São casos GRAVES notificados (internação), pela cidade onde a pessoa mora. Casos leves "
                     "não entram nesta base. O mês atual e as últimas 2 semanas ainda estão incompletos."
                   + "\n🩺 Com sintomas (febre, tosse, falta de ar): procure a unidade de saúde; use máscara perto de "
                     "outras pessoas; mantenha a vacina em dia. Falta de ar = procure atendimento na hora."),
        "fonte": "Portal de Dados Abertos do SUS — SRAG 2019 a 2026 (SIVEP-Gripe)",
        "link": PAGINA,
        "data_dado": agora.strftime("%d/%m/%Y"),  # dia em que a base nova saiu (o titulo traz a data da base)
    }


def coletar(state: Dict[str, Any], agora: datetime) -> List[Dict[str, Any]]:
    """1x por dia confere se saiu arquivo novo; se saiu, baixa (~20 MB), conta e manda o card."""
    cache = state.setdefault("srag", {})
    hoje = agora.strftime("%Y-%m-%d")
    if cache.get("checado_em") == hoje:
        return []
    cache["checado_em"] = hoje
    url = link_atual()
    if not url or url == cache.get("arquivo"):
        return []
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=180) as r:
        dados = contar(r.read())
    cache["arquivo"] = url
    cache["dados"] = dados
    print(f"[srag] base nova: {url.rsplit('/', 1)[-1]}")
    return [montar_card(dados, url, agora)]
