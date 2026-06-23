"""Leitura DIRETA dos relÃ³gios Control iD (substitui o PDF do KI PONTO).

Puxa as marcaÃ§Ãµes (AFD, Portaria 671) e o cadastro de usuÃ¡rios (nome + PIS)
direto dos relÃ³gios na rede e devolve a apuraÃ§Ã£o no MESMO formato do
`espelho_ponto.parse_espelho_pdf`, para reaproveitar a UI e o upsert em
`controle_ponto` que jÃ¡ existem.

Regras (iguais ao espelho_ponto / CLT):
- pares entrada/saÃ­da â†’ minutos trabalhados;
- dia Ãºtil sem marcaÃ§Ã£o â†’ falta (F); fim de semana sem marcaÃ§Ã£o â†’ ignorado;
- domingo/feriado trabalhado â†’ tudo extra 100%;
- excedente em dia Ãºtil acima da tolerÃ¢ncia â†’ extra 50%; dÃ©ficit â†’ dÃ©bito;
- tolerÃ¢ncia diÃ¡ria de 10 min (CLT art. 58 Â§1Âº).

Config por variÃ¡veis de ambiente (.env do backend):
  IDCLASS_IPS=192.168.0.20,192.168.0.21,192.168.0.22,192.168.0.23,192.168.0.55
  IDCLASS_LOGIN=usuario_admin
  IDCLASS_PASSWORD=senha
"""
from __future__ import annotations

import os
import re
import ssl
import json
import urllib.request
from datetime import date, datetime
from collections import defaultdict

_SSL = ssl._create_unverified_context()  # relÃ³gios usam certificado autoassinado (LAN)
TOLERANCIA_MIN = 10

# Jornada contratual padrÃ£o por dia da semana, em minutos (0=seg â€¦ 6=dom).
# 44h/semana com compensaÃ§Ã£o de sÃ¡bado = 8h48/dia Ãºtil = 528 min. SÃ¡b/Dom = 0.
JORNADA_PADRAO = {0: 528, 1: 528, 2: 528, 3: 528, 4: 528, 5: 0, 6: 0}
FERIADOS: set[str] = set()  # 'YYYY-MM-DD' â€” trabalho nesses dias Ã© 100%


def _ips() -> list[str]:
    raw = os.getenv("IDCLASS_IPS", "192.168.0.20,192.168.0.21,192.168.0.22,192.168.0.23,192.168.0.55")
    return [x.strip() for x in raw.split(",") if x.strip()]


def _post(url: str, body: dict, timeout: int = 15) -> str:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout, context=_SSL) as r:
        return r.read().decode("utf-8", "replace")


def _norm_pis(v) -> str:
    """SÃ³ dÃ­gitos, sem zeros Ã  esquerda (AFD usa 12 dÃ­g.; cadastro do usuÃ¡rio, 11)."""
    d = "".join(c for c in str(v or "") if c.isdigit())
    return d.lstrip("0")


def _login(ip: str) -> str | None:
    resp = _post(f"https://{ip}/login.fcgi",
                 {"login": os.getenv("IDCLASS_LOGIN", ""), "password": os.getenv("IDCLASS_PASSWORD", "")})
    return json.loads(resp).get("session")


def _carregar_usuarios(ip: str, sess: str, mapa: dict) -> None:
    offset = 0
    while True:
        resp = _post(f"https://{ip}/load_users.fcgi?session={sess}", {"limit": 100, "offset": offset})
        users = json.loads(resp).get("users", [])
        if not users:
            break
        for u in users:
            k = _norm_pis(u.get("pis") or u.get("cpf"))
            if k and k not in mapa:
                mapa[k] = {"nome": (u.get("name") or "").strip(),
                           "cpf": str(u.get("pis") or u.get("cpf") or "")}
        offset += len(users)
        if len(users) < 100:
            break


def _get_afd(ip: str, sess: str, inicio: date) -> str:
    body = {"initial_date": {"day": inicio.day, "month": inicio.month, "year": inicio.year}}
    return _post(f"https://{ip}/get_afd.fcgi?session={sess}&mode=671", body)


def _parse_afd(texto: str):
    """MarcaÃ§Ãµes do AFD 671 por posiÃ§Ã£o fixa (registro tipo 3 = 50 chars)."""
    out = []
    for linha in texto.splitlines():
        linha = linha.rstrip("\r\n")
        if len(linha) < 46 or linha[9:10] != "3":
            continue
        mt = re.match(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})", linha[10:34])
        if not mt:
            continue
        dt = datetime(*(int(mt.group(i)) for i in range(1, 7)))
        out.append((_norm_pis(linha[34:46]), dt))
    return out


def _apura_dia(horarios: list[datetime]):
    """(status|None, trabalhado, contratual, extra50, extra100, debito) em minutos."""
    horarios = sorted(horarios)
    wd = horarios[0].weekday()
    feriado = horarios[0].date().isoformat() in FERIADOS
    fim_semana = wd in (5, 6)

    trabalhado = 0
    for i in range(0, len(horarios) - 1, 2):  # pares entrada/saÃ­da
        trabalhado += int((horarios[i + 1] - horarios[i]).total_seconds() // 60)

    # QUALQUER batida (1 a 4) = PRESENÃ‡A. Ãmpar (esqueceu uma) = presente, mas
    # sem calcular dÃ©bito/extra (a hora nÃ£o Ã© confiÃ¡vel â€” fica pro ajuste manual).
    if len(horarios) % 2 != 0:
        return "P", trabalhado, 0, 0, 0, 0
    if wd == 6 or feriado:                       # domingo/feriado = 100%
        return "P", trabalhado, 0, 0, trabalhado, 0
    contratual = JORNADA_PADRAO.get(wd, 0)
    if contratual == 0:                          # sÃ¡bado sem escala = 100%
        return "P", trabalhado, 0, 0, trabalhado, 0
    delta = trabalhado - contratual
    extra50 = delta if delta > TOLERANCIA_MIN else 0
    debito = -delta if delta < -TOLERANCIA_MIN else 0
    return "P", trabalhado, contratual, extra50, 0, debito


def coletar_dos_relogios(mes: int, ano: int):
    """PULL: lÃª os relÃ³gios na LAN. Devolve (usuarios, marcacoes, aparelhos).

    `marcacoes` Ã© uma lista de (pis, datetime). Esta Ã© a ÃšNICA parte que precisa
    de acesso Ã  rede interna â€” roda na PONTE (PC da empresa) ou em dev local.
    O VPS, que NÃƒO enxerga os relÃ³gios, nÃ£o chama isto: recebe os dados prontos
    da ponte e usa `apurar_de_marcacoes`.
    """
    inicio = date(ano, mes, 1)
    usuarios: dict = {}
    marcacoes: list = []
    aparelhos = []

    for ip in _ips():
        try:
            sess = _login(ip)
            if not sess:
                raise RuntimeError("login nÃ£o retornou sessÃ£o (verifique IDCLASS_LOGIN/PASSWORD)")
            _carregar_usuarios(ip, sess, usuarios)
            for pis, dt in _parse_afd(_get_afd(ip, sess, inicio)):
                if dt.year == ano and dt.month == mes:
                    marcacoes.append((pis, dt))
            aparelhos.append({"ip": ip, "status": "ok"})
        except Exception as e:
            aparelhos.append({"ip": ip, "status": "erro", "erro": str(e)})

    return usuarios, marcacoes, aparelhos


def apurar_de_marcacoes(usuarios: dict, marcacoes: list, mes: int, ano: int,
                        aparelhos: list | None = None) -> dict:
    """APURAÃ‡ÃƒO PURA: recebe os dados jÃ¡ lidos e devolve no formato do espelho.

    NÃƒO acessa rede â€” roda em qualquer lugar (inclusive no VPS). `usuarios` Ã© o
    mapa {pis_norm: {nome, cpf}}; `marcacoes`, uma lista de (pis_norm, datetime).
    """
    por_dia: dict = defaultdict(list)
    for pis, dt in marcacoes:
        if dt.year == ano and dt.month == mes:
            por_dia[(pis, dt.date().isoformat())].append(dt)

    func: dict = {}
    for (pis, dia_iso), horarios in por_dia.items():
        status, trab, contr, e50, e100, deb = _apura_dia(horarios)
        if status is None:
            continue
        u = usuarios.get(pis)
        reg = func.setdefault(pis, {
            "nome": (u["nome"] if u else f"PIS {pis}"),
            "cpf": (u["cpf"] if u else pis),
            "dias": {}, "trabalhado_min": 0, "contratual_min": 0,
            "extra50_min": 0, "extra100_min": 0, "debito_min": 0,
        })
        reg["dias"][dia_iso] = status
        if status == "P":
            reg["trabalhado_min"] += trab
            reg["contratual_min"] += contr
            reg["extra50_min"] += e50
            reg["extra100_min"] += e100
            reg["debito_min"] += deb

    def _h(m):
        return round(m / 60, 2)

    funcionarios = []
    tot = {"P": 0, "F": 0, "FJ": 0, "AT": 0}
    t50 = t100 = tdeb = 0
    for pis, reg in func.items():
        cont = {s: sum(1 for v in reg["dias"].values() if v == s) for s in tot}
        for s in tot:
            tot[s] += cont[s]
        t50 += reg["extra50_min"]
        t100 += reg["extra100_min"]
        tdeb += reg["debito_min"]
        funcionarios.append({
            "pis": pis,
            "nome": reg["nome"], "cpf": reg["cpf"],
            "dias": dict(sorted(reg["dias"].items())),
            "presencas": cont["P"], "faltas": cont["F"],
            "justificadas": cont["FJ"], "atestados": cont["AT"],
            "horas_trabalhadas": _h(reg["trabalhado_min"]),
            "horas_contratuais": _h(reg["contratual_min"]),
            "extra50_horas": _h(reg["extra50_min"]),
            "extra100_horas": _h(reg["extra100_min"]),
            "debito_horas": _h(reg["debito_min"]),
        })
    funcionarios.sort(key=lambda f: f["nome"])

    return {
        "periodo": {"mes": mes, "ano": ano},
        "fonte": "Control iD (leitura direta dos relÃ³gios)",
        "aparelhos": aparelhos or [],
        "funcionarios": funcionarios,
        "estatisticas": {
            "total_funcionarios": len(funcionarios),
            "total_presencas": tot["P"], "total_faltas": tot["F"],
            "total_justificadas": tot["FJ"], "total_atestados": tot["AT"],
            "total_extra50_horas": _h(t50),
            "total_extra100_horas": _h(t100),
            "total_debito_horas": _h(tdeb),
        },
    }


def apurar_periodo(mes: int, ano: int) -> dict:
    """ConveniÃªncia (uso LOCAL/dev): lÃª os relÃ³gios e jÃ¡ apura.

    Atalho de `coletar_dos_relogios` + `apurar_de_marcacoes`. No VPS NÃƒO use isto
    (ele nÃ£o acessa a LAN); lÃ¡ o endpoint usa `apurar_de_marcacoes` com os dados
    que a ponte empurrou.
    """
    usuarios, marcacoes, aparelhos = coletar_dos_relogios(mes, ano)
    return apurar_de_marcacoes(usuarios, marcacoes, mes, ano, aparelhos)
