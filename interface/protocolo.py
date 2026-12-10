"""Parser do protocolo serial do exoesqueleto (ver docs/PROTOCOLO.md).

Separado da interface gráfica para poder ser testado e reutilizado em scripts
(por exemplo, para os experimentos de medição temporal).
"""
from dataclasses import dataclass, field

ESTADOS = ("PARADO", "AGUARDANDO", "EXECUTANDO", "EMERGENCIA")

# S,<tarefa>,... (uma linha por função periódica)
CAMPOS_STATS = ("n", "T_us", "per_med", "per_min", "per_max", "jit_max", "jit_p99",
                "exec_med", "exec_max", "D_us", "dl_perdidos", "atrasos",
                "resp_med", "resp_max", "atraso_ini_max")
# S,RT1 / S,RT3 / S,RT3T
CAMPOS_LAT = ("n", "ultimo_us", "medio_us", "max_us", "min_us")
# S,CPU,janela_us,ocup_controle_pct,ocup_comunic_pct
CAMPOS_CPU = ("janela_us", "ocup_controle_pct", "ocup_comunic_pct")
# S,BT,cliente_conectado,linhas_enviadas,falhas_envio,comandos_recebidos (versão Bluetooth)
CAMPOS_BT = ("cliente", "linhas_enviadas", "falhas_envio", "comandos_recebidos")
# S,COM,...
CAMPOS_COM = ("eventos_perdidos", "linhas_descartadas", "botao_perdidos",
              "telem_enviadas", "cmds_recebidos", "linhas_longas", "carga_us")


@dataclass
class Telemetria:
    t_ms: int
    estado: str
    ang: float
    ref: float
    forca: float
    pwm: int
    rep: int
    pot_mv: float = float("nan")


@dataclass
class Evento:
    t_ms: int
    nome: str
    valor: float


@dataclass
class Resposta:
    ok: bool
    comando: str
    detalhe: str = ""


@dataclass
class Info:
    tipo: str
    campos: dict = field(default_factory=dict)
    bruto: str = ""


@dataclass
class Estatistica:
    nome: str
    valores: dict


def interpretar(linha: str):
    """Converte uma linha recebida da ESP32 em objeto; None se não reconhecer."""
    linha = linha.strip()
    if len(linha) < 2 or linha[1] != ",":
        return None
    p = linha.split(",")
    tipo = p[0]
    try:
        if tipo == "T" and len(p) in (8, 9):
            mv = float(p[8]) if len(p) == 9 else float("nan")
            return Telemetria(int(p[1]), p[2], float(p[3]), float(p[4]),
                              float(p[5]), int(p[6]), int(p[7]), mv)
        if tipo == "E" and len(p) == 4:
            return Evento(int(p[1]), p[2], float(p[3]))
        if tipo == "A":
            return Resposta(True, p[1], ",".join(p[2:]))
        if tipo == "N":
            return Resposta(False, p[1], ",".join(p[2:]))
        if tipo == "I":
            campos = {}
            for item in p[2:]:
                if "=" in item:
                    k, v = item.split("=", 1)
                    campos[k] = v
            return Info(p[1], campos, linha)
        if tipo == "S":
            if p[1] == "STACK" and len(p) == 4:
                return Estatistica("STACK_" + p[2], {"livre_bytes": int(p[3])})
            if p[1] in ("RT1", "RT3", "RT3T") and len(p) == 2 + len(CAMPOS_LAT):
                return Estatistica(p[1], {k: float(v) for k, v in zip(CAMPOS_LAT, p[2:])})
            if p[1] == "CPU" and len(p) == 2 + len(CAMPOS_CPU):
                return Estatistica("CPU", {k: float(v) for k, v in zip(CAMPOS_CPU, p[2:])})
            if p[1] == "BT" and len(p) == 2 + len(CAMPOS_BT):
                return Estatistica("BT", {k: float(v) for k, v in zip(CAMPOS_BT, p[2:])})
            if p[1] == "COM" and len(p) == 2 + len(CAMPOS_COM):
                return Estatistica("COM", {k: float(v) for k, v in zip(CAMPOS_COM, p[2:])})
            if len(p) == 2 + len(CAMPOS_STATS):
                vals = {k: float(v) for k, v in zip(CAMPOS_STATS, p[2:])}
                return Estatistica(p[1], vals)
    except (ValueError, IndexError):
        return None
    return None


# ---- Montagem dos comandos PC -> ESP32 ----
def cmd_start(ang_min, ang_max, periodo_s, reps, gatilho):
    return f"START,{ang_min:g},{ang_max:g},{periodo_s:g},{int(reps)},{1 if gatilho else 0}"


def cmd_pid(kp, ki, kd, zm=None):
    s = f"PID,{kp:g},{ki:g},{kd:g}"
    return s + (f",{zm:g}" if zm is not None else "")


# =============================================================================
#  Portas: cabo USB ou Bluetooth
# =============================================================================
def tipo_porta(info):
    """'usb', 'bt', 'bt_entrada' ou 'outro' a partir de um item de list_ports."""
    hwid = (getattr(info, "hwid", "") or "").upper()
    desc = (getattr(info, "description", "") or "").lower()
    if "BTHENUM" in hwid or "bluetooth" in desc or "rfcomm" in (info.device or "").lower():
        # O Windows cria DUAS portas por aparelho pareado. A de "entrada" não tem
        # o endereço do aparelho (só zeros) e não serve para conectar na ESP32.
        if "BTHENUM" in hwid and "000000000000" in hwid:
            return "bt_entrada"
        return "bt"
    if "USB" in hwid or "usb" in desc or "cp210" in desc or "ch340" in desc:
        return "usb"
    return "outro"


ROTULO_TIPO = {"usb": "cabo USB", "bt": "Bluetooth", "bt_entrada": "Bluetooth (entrada - não use)",
               "outro": ""}


def listar_portas():
    """Lista [(porta, texto para mostrar)], Bluetooth utilizável primeiro marcado."""
    try:
        import serial.tools.list_ports
    except ImportError:
        return []
    saida = []
    for info in serial.tools.list_ports.comports():
        rot = ROTULO_TIPO[tipo_porta(info)]
        saida.append((info.device, f"{info.device} - {rot}" if rot else info.device))
    return saida


def porta_do_texto(texto):
    """'COM7 - Bluetooth' -> 'COM7' (aceita também 'socket://...' digitado)."""
    return texto.split(" - ", 1)[0].strip()


def canal_da_porta(porta):
    """'usb', 'bt', 'rede' ou 'outro' para gravar junto com os ensaios."""
    if porta.startswith(("socket://", "rfc2217://")):
        return "rede"
    try:
        import serial.tools.list_ports
        for info in serial.tools.list_ports.comports():
            if info.device == porta:
                t = tipo_porta(info)
                return "bt" if t.startswith("bt") else t
    except ImportError:
        pass
    return "outro"
