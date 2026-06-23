"""Ponte de Ponto NexaRH â€” lÃª os relÃ³gios Control iD (LAN) e empurra pro RH (VPS).

Roda no PC da empresa, na MESMA rede dos relÃ³gios. NÃƒO precisa abrir nada na
internet: sÃ³ faz conexÃµes de SAÃDA (relÃ³gios locais + API do RH na nuvem). Os
relÃ³gios nunca ficam expostos.

Modos:
  python bridge_ponto.py --once     # sincroniza UMA vez (use no Agendador, 22h)
  python bridge_ponto.py --watch    # fica de olho no botÃ£o "Atualizar" (~1 min)

ConfiguraÃ§Ã£o: arquivo `.env` neste diretÃ³rio (veja `.env.exemplo`). Precisa das
credenciais dos relÃ³gios (IDCLASS_*) e do RH (RH_*).
"""
import os
import sys
import json
import time
import ssl
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime


def _carregar_env():
    """LÃª o .env deste diretÃ³rio para as variÃ¡veis de ambiente (sem dependÃªncias)."""
    aqui = os.path.dirname(os.path.abspath(__file__))
    caminho = os.path.join(aqui, ".env")
    if os.path.exists(caminho):
        with open(caminho, encoding="utf-8") as fh:
            for linha in fh:
                linha = linha.strip()
                if linha and not linha.startswith("#") and "=" in linha:
                    chave, valor = linha.split("=", 1)
                    os.environ.setdefault(chave.strip(), valor.strip())


_carregar_env()
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ponto_controlid as pc  # reaproveita o PULL dos relÃ³gios (mesmo arquivo da API)

_SSL = ssl._create_unverified_context()
RH_API_URL = os.getenv("RH_API_URL", "").rstrip("/")
RH_LOGIN = os.getenv("RH_LOGIN", "")
RH_SENHA = os.getenv("RH_SENHA", "")
RH_EMPRESA_ID = os.getenv("RH_EMPRESA_ID", "")

_token_cache = {"valor": None}

LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sync.log")


def _log(msg: str):
    """Escreve no console E no sync.log (com data/hora) â€” pra auditar cada rodada."""
    linha = f"{datetime.now():%Y-%m-%d %H:%M:%S} | {msg}"
    print(linha, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(linha + "\n")
    except Exception:
        pass


def _login_rh() -> str:
    """Loga no RH (form-urlencoded, igual Ã  tela de login) e devolve o access_token."""
    if not RH_API_URL or not RH_LOGIN:
        raise RuntimeError("Configure RH_API_URL, RH_LOGIN e RH_SENHA no arquivo .env")
    campos = {"username": RH_LOGIN, "password": RH_SENHA}
    if RH_EMPRESA_ID:
        campos["empresa_id"] = RH_EMPRESA_ID
    dados = urllib.parse.urlencode(campos).encode()
    req = urllib.request.Request(
        f"{RH_API_URL}/auth/login", data=dados,
        headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST")
    with urllib.request.urlopen(req, timeout=30, context=_SSL) as r:
        return json.loads(r.read().decode())["access_token"]


def _req_rh(metodo: str, caminho: str, corpo=None, timeout: int = 120):
    """Request autenticado ao RH, com cache de token e re-login automÃ¡tico em 401."""
    for tentativa in (1, 2):
        if not _token_cache["valor"]:
            _token_cache["valor"] = _login_rh()
        cabecalhos = {"Authorization": f"Bearer {_token_cache['valor']}"}
        dados = None
        if corpo is not None:
            dados = json.dumps(corpo).encode()
            cabecalhos["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{RH_API_URL}{caminho}", data=dados,
                                     headers=cabecalhos, method=metodo)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=_SSL) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 401 and tentativa == 1:
                _token_cache["valor"] = None  # token expirou -> reloga e tenta de novo
                continue
            raise


def sincronizar() -> dict:
    """LÃª os relÃ³gios e empurra pro RH. Devolve o resumo do servidor."""
    agora = datetime.now()
    usuarios, marcacoes, aparelhos = pc.coletar_dos_relogios(agora.month, agora.year)

    ok = [a for a in aparelhos if a.get("status") == "ok"]
    for a in (x for x in aparelhos if x.get("status") != "ok"):
        _log(f"  ! relogio {a['ip']}: {a.get('erro')}")

    payload = {
        "mes": agora.month, "ano": agora.year,
        "usuarios": [{"pis": k, "nome": v["nome"], "cpf": v["cpf"]}
                     for k, v in usuarios.items()],
        "marcacoes": [{"pis": pis, "dh": dt.isoformat()} for pis, dt in marcacoes],
    }
    resumo = _req_rh("POST", "/ponto/receber-sync", payload)
    _log(f"OK | relogios {len(ok)}/{len(aparelhos)} | marcacoes={len(marcacoes)} | "
         f"dias_gravados={resumo.get('dias_gravados')} | "
         f"casados={resumo.get('casados')}/{resumo.get('funcionarios')}")
    return resumo


def modo_watch(intervalo: int = 60):
    """Fica de olho no botÃ£o 'Atualizar' do RH e sincroniza quando solicitado."""
    _log(f"[watch] de olho no botao Atualizar a cada {intervalo}s (Ctrl+C para sair)...")
    while True:
        try:
            if _req_rh("GET", "/ponto/sync-pendente", timeout=30).get("pendente"):
                _log("[watch] pedido recebido -> sincronizando...")
                sincronizar()
        except KeyboardInterrupt:
            raise
        except Exception as e:
            _log(f"[watch] erro (segue tentando): {e}")
            _token_cache["valor"] = None
        time.sleep(intervalo)


if __name__ == "__main__":
    modo = sys.argv[1] if len(sys.argv) > 1 else "--once"
    try:
        if modo == "--watch":
            modo_watch(int(os.getenv("WATCH_INTERVALO", "60")))
        else:
            sincronizar()
    except KeyboardInterrupt:
        print("\nEncerrado.")
    except Exception as e:
        _log(f"ERRO: {e}")
        sys.exit(1)
