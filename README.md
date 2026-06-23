# 🕐 Integração de Ponto Biométrico — Control iD → RH na nuvem

Ponte que lê as marcações de relógios de ponto biométricos **Control iD** (REP, Portaria 671)
na **rede interna** da empresa e sincroniza com um sistema de RH hospedado na **nuvem** —
automaticamente todos os dias e sob demanda.

> 🧩 Componente extraído de um sistema de RH **em produção**. Demonstra integração com
> hardware (IoT), parsing de **AFD / Portaria 671** e uma arquitetura **ponte LAN ↔ nuvem** segura.
> Código **sanitizado** para portfólio (sem credenciais nem dados reais).

---

## 🎯 O problema
Os relógios de ponto ficam na **rede interna** da empresa (`192.168.x.x`). O RH roda num
**servidor na nuvem (VPS)**, que **não alcança** essa rede privada. Como sincronizar sem
**expor os relógios na internet** (o que seria um risco de segurança)?

## 🌉 A solução: uma ponte local
```
 [Relógios Control iD]  ──lê (LAN)──►  [Ponte: PC na empresa]  ──empurra (HTTPS)──►  [RH na nuvem]
   rede interna                         só conexões de saída                          VPS
```
- A ponte roda **dentro** da empresa, na mesma rede dos relógios.
- Faz **apenas conexões de saída** → os relógios **nunca** ficam expostos.
- Roda **agendada (22h)** + um modo **"de olho"** que atende um botão *Atualizar* do RH em ~1 min.

## ⚙️ Como funciona
1. **Login** no relógio (`POST /login.fcgi`) → sessão.
2. **Puxa o AFD** (`POST /get_afd.fcgi`, modo 671) — o arquivo legal com as marcações.
3. **Faz o parsing** do AFD por posição fixa (registro tipo 3 → NSR, data/hora ISO, PIS, CRC).
4. **Apura** o dia (pares entrada/saída → minutos; extra 50%/100%; débito; tolerância CLT de 10 min).
5. **Empurra** os dados pro RH via API HTTPS, que grava presença e horas.

## 🧰 Stack & conceitos
- **Python** — só biblioteca padrão (`urllib`, `ssl`, `json`): zero dependências, fácil de implantar.
- **API Control iD** (REP iDClass): `login.fcgi`, `get_afd.fcgi`, `load_users.fcgi` (com paginação).
- **AFD / Portaria 671** — formato legal brasileiro de registro de ponto.
- **Resiliência:** cache de token + re-login automático em 401; tolera relógio offline.
- **Deploy:** Agendador de Tarefas do Windows (sync 22h + watch no logon) com log auditável.

## 📂 Arquivos
| Arquivo | O que faz |
|---|---|
| `ponto_controlid.py` | Cliente Control iD + parser de AFD + motor de apuração (CLT) |
| `bridge_ponto.py` | A ponte: lê os relógios e empurra pro RH (`--once` e `--watch`, com `sync.log`) |
| `.env.example` | Configuração (IPs dos relógios, credenciais, URL do RH) |

## ▶️ Uso
```bash
cp .env.example .env          # preencha as credenciais
python bridge_ponto.py --once   # sincroniza uma vez (ideal para o agendador das 22h)
python bridge_ponto.py --watch  # fica de olho no botão "Atualizar" do RH
```

## 📝 O que este projeto demonstra
- Integração com **hardware/IoT** e leitura de protocolo legal (AFD 671).
- Desenho de **arquitetura segura** (ponte unidirecional LAN→nuvem, sem expor dispositivos).
- **Automação** confiável (agendamento, re-tentativa, logging, idempotência).
- Python limpo, comentado e **sem dependências**.
