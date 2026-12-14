"""Dinheiro federal para Junqueiropolis (Portal da Transparencia, API oficial; chave no secret TRANSPARENCIA_KEY).

Fase 1: so COLETA e REGISTRA em state/emendas.json (dados publicos) para conferirmos o formato real.
Os avisos no grupo so serao ligados depois dessa conferencia.
"""
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from typing import Any, Dict, List

API = "https://api.portaldatransparencia.gov.br/api-de-dados"
IBGE = {"junqueiropolis": "3526001", "dracena": "3514403"}


def _get(caminho: str, params: Dict[str, Any], chave: str) -> Any:
    url = f"{API}/{caminho}?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"chave-api-dados": chave, "Accept": "application/json",
                                               "User-Agent": "MonitoramentoJP/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def coletar(path_saida: str, agora: datetime, cidade: str = "junqueiropolis") -> Dict[str, Any]:
    chave = (os.environ.get("TRANSPARENCIA_KEY") or "").strip()
    try:
        banco = json.load(open(path_saida, encoding="utf-8"))
    except Exception:
        banco = {}
    if not chave:
        return banco
    ult = banco.get("ultima_coleta", "")
    if ult and (agora.replace(tzinfo=None) - datetime.fromisoformat(ult)).total_seconds() < 6 * 3600:
        return banco  # a cada 6 h (a API tem limite de consultas)
    ibge = IBGE[cidade]
    erros: List[str] = []
    transf: List[Any] = []
    for k in range(3):  # mes atual e 2 anteriores
        mes = (agora.replace(day=1) - timedelta(days=28 * k)).strftime("%Y%m")
        for pagina in range(1, 11):
            try:
                lote = _get("despesas/transferencias", {"mesAno": mes, "codigoIbge": ibge, "pagina": pagina}, chave)
            except Exception as e:
                erros.append(f"transferencias {mes} p{pagina}: {str(e)[:150]}")
                break
            if not lote:
                break
            transf += lote
    conv: List[Any] = []
    for pagina in range(1, 6):
        try:
            lote = _get("convenios", {"codigoIBGE": ibge, "dataInicial": f"01/01/{agora.year - 1}",
                                      "dataFinal": agora.strftime("%d/%m/%Y"), "pagina": pagina}, chave)
        except Exception as e:
            erros.append(f"convenios p{pagina}: {str(e)[:150]}")
            break
        if not lote:
            break
        conv += lote
    tipos: Any = banco.get("tipos_transferencia")
    if not tipos:
        try:
            tipos = _get("despesas/tipo-transferencia", {}, chave)
        except Exception as e:
            erros.append(f"tipos: {str(e)[:150]}")
    banco.update({"ultima_coleta": agora.replace(tzinfo=None).isoformat(timespec="seconds"), "cidade": cidade,
                  "ibge": ibge, "transferencias": transf[:400], "convenios": conv[:200], "tipos_transferencia": tipos,
                  "erros": erros, "n_transferencias": len(transf), "n_convenios": len(conv)})
    with open(path_saida, "w", encoding="utf-8") as f:
        json.dump(banco, f, ensure_ascii=False, indent=1)
    print(f"[emendas] {len(transf)} transferencias, {len(conv)} convenios, {len(erros)} erro(s)")
    return banco
