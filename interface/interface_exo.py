"""Interface de supervisão do exoesqueleto (PC <-> ESP32 via USB/UART).

Uso:
    pip install -r requirements.txt
    python interface_exo.py          # conecta na ESP32
    python interface_exo.py --demo   # sem ESP32: dispositivo simulado no próprio PC
"""
import argparse
import csv
import math
import queue
import random
import threading
import time
import tkinter as tk
from collections import deque
from datetime import datetime
from tkinter import ttk, messagebox, filedialog

import matplotlib
matplotlib.use("TkAgg")
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg  # noqa: E402

try:
    import serial
    import serial.tools.list_ports
except ImportError:  # permite rodar o --demo sem pyserial
    serial = None

import protocolo as proto  # noqa: E402

BAUD = 115200
JANELA_S = 15.0          # segundos mostrados no gráfico

# Rotinas prontas: (ang_min, ang_max, período_s, repetições)
# Velocidades na faixa de CPMs comerciais de cotovelo (35 a 135 °/min em média).
# Período = 2 x amplitude / velocidade média.
PRESETS = {
    "Teste de sentido (30°–60°, 120 °/min)": (30, 60, 30.0, 1),
    "Leve (20°–60°, 60 °/min)": (20, 60, 80.0, 3),
    "Moderada (15°–80°, 90 °/min)": (15, 80, 87.0, 3),
    "Amplitude máxima (15°–85°, 135 °/min)": (15, 85, 62.0, 3),
    # Para apresentação: pico de 7,5 °/s, exige "Velocidade máx." >= 8
    "Demonstração rápida (20°–80°, 288 °/min) [vel. máx. 8]": (20, 80, 25.0, 2),
    # Pico de 18 °/s: sobe e desce em 7 s. Exige "Vel. máx." >= 18
    "Demonstração máxima (20°–60°, 7 s) [vel. máx. 18]": (20, 60, 7.0, 3),
    "Personalizada": None,
}
VEL_MAX_PADRAO = 4.0   # °/s, igual ao firmware (VEL_MAX_ROTINA_DPS)
VEL_MAX_ABS = 30.0     # teto do comando VELMAX (igual ao firmware)

CORES_ESTADO = {"PARADO": "#6b7280", "AGUARDANDO": "#d97706",
                "EXECUTANDO": "#16a34a", "EMERGENCIA": "#dc2626"}


# =============================================================================
#  Comunicação serial em thread separada
# =============================================================================
class Conexao:
    def __init__(self, fila_rx: queue.Queue):
        self.fila_rx = fila_rx
        self.porta = None
        self._rodando = False
        self._thread = None
        self._lock_tx = threading.Lock()

    @property
    def conectado(self):
        return self.porta is not None

    def abrir(self, nome_porta: str, demo=False):
        # serial_for_url aceita "COM5" (cabo ou Bluetooth) e também "socket://ip:porta"
        # write_timeout: se a porta não aceitar o envio em 1 s (ex.: porta Bluetooth
        # de "entrada" ou ESP sem responder), o envio falha em vez de travar a tela.
        self.porta = DispositivoDemo() if demo else serial.serial_for_url(
            nome_porta, baudrate=BAUD, timeout=0.1, write_timeout=1.0)
        self._rodando = True
        self._thread = threading.Thread(target=self._ler, daemon=True)
        self._thread.start()

    def fechar(self):
        self._rodando = False
        if self._thread:
            self._thread.join(timeout=1)
        if self.porta:
            try:
                self.porta.close()
            except Exception:
                pass
        self.porta = None

    def enviar(self, linha: str):
        if not self.porta:
            return False
        try:
            with self._lock_tx:
                self.porta.write((linha.strip() + "\n").encode("ascii", "ignore"))
        except Exception as e:   # tempo esgotado ou porta caiu
            self.fila_rx.put(("ERRO", f"envio falhou ({e}). Porta Bluetooth errada (use a de saída) "
                                      "ou ESP sem responder: desconecte e conecte de novo."))
            return False
        return True

    def _ler(self):
        buf = b""
        while self._rodando:
            try:
                dados = self.porta.read(256)
            except Exception as e:  # cabo desconectado etc.
                self.fila_rx.put(("ERRO", str(e)))
                break
            if not dados:
                continue
            buf += dados
            while b"\n" in buf:
                linha, buf = buf.split(b"\n", 1)
                self.fila_rx.put(("RX", linha.decode("ascii", "ignore").strip()))


# =============================================================================
#  Dispositivo simulado para testar a interface sem a ESP32 (--demo)
#  Imita o protocolo do firmware de forma simplificada.
# =============================================================================
class DispositivoDemo:
    def __init__(self):
        self._saida = queue.Queue()
        self._lock = threading.Lock()
        self.estado = "PARADO"
        self.ang, self.w, self.ref, self.forca, self.pwm, self.rep = 10.0, 0.0, 10.0, 0.0, 0, 0
        self.rotina = None
        self.t_rot = 0.0
        self.kp, self.ki, self.kd = 100.0, 80.0, 1.5
        self.integral = 0.0
        self.t0 = time.time()
        self._vivo = True
        threading.Thread(target=self._laco, daemon=True).start()
        self._escrever("I,BOOT,versao=demo,exec=demo,sim=1,deadman=0")

    def _ms(self):
        return int((time.time() - self.t0) * 1000)

    def _escrever(self, s):
        self._saida.put((s + "\n").encode())

    def write(self, dados: bytes):
        for linha in dados.decode().strip().splitlines():
            self._comando(linha.strip())

    def read(self, n):
        try:
            return self._saida.get(timeout=0.1)
        except queue.Empty:
            return b""

    def close(self):
        self._vivo = False

    def _comando(self, linha):
        p = linha.split(",")
        c = p[0].upper()
        with self._lock:
            if c == "PING":
                self._escrever("A,PING")
            elif c == "START" and len(p) == 6:
                if self.estado != "PARADO":
                    self._escrever("N,START,estado")
                    return
                self.rotina = [float(x) for x in p[1:]]
                self.estado = "AGUARDANDO"
                self._escrever("A,START")
                if self.rotina[4] == 0:
                    self._iniciar()
            elif c == "STOP":
                if self.estado in ("AGUARDANDO", "EXECUTANDO"):
                    self.estado = "PARADO"
                    self._escrever("A,STOP")
                else:
                    self._escrever("N,STOP,estado")
            elif c == "RESET":
                if self.estado == "EMERGENCIA":
                    self.estado = "PARADO"
                    self._escrever("A,RESET")
                else:
                    self._escrever("N,RESET,estado")
            elif c == "FORCA" and len(p) == 2:
                self.forca = float(p[1])
                self._escrever("A,FORCA")
            elif c == "SIMPOS" and len(p) == 2:
                self.ang = float(p[1])
                self._escrever("A,SIMPOS")
            elif c == "PID" and len(p) >= 4:
                self.kp, self.ki, self.kd = (float(x) for x in p[1:4])
                self._escrever("A,PID")
            elif c == "STATS":
                for nome, T in (("LerSens", 5000), ("ExecPID", 10000),
                                ("RotFisio", 20000), ("LerCell", 12000), ("Comunic", 20000)):
                    self._escrever(f"S,{nome},1000,{T},{T}.0,{T-40},{T+40},40,20,35.0,60,"
                                   f"{T//2},0,0,40.0,80,30")
                self._escrever("S,RT1,1,21000,21000.0,21000,21000")
                self._escrever("S,RT3,1,2,2.0,2,2")
                self._escrever("S,RT3T,1,30,30.0,30,30")
                self._escrever("S,CPU,10000000,1.50,2.00")
                self._escrever("S,COM,0,0,0,500,3,0,0")
                self._escrever("S,BT,0,0,0,0")
                self._escrever("A,STATS")
            elif c == "CFG":
                self._escrever(f"I,CFG,kp={self.kp},ki={self.ki},kd={self.kd},zm=80,"
                               "cal_min_mv=300,cal_max_mv=3000,limiar_n=5,escala_hx=1,sim=1,deadman=0")
                self._escrever("A,CFG")
            elif c == "VELMAX" and len(p) == 2:
                self._escrever(f"A,VELMAX,{float(p[1]):.1f}")
            elif c in ("TARA", "LIMIAR", "ZERAR", "SALVAR", "PADRAO", "TELEM", "ESCALA", "CARGA"):
                self._escrever(f"A,{c}")
            elif c in ("CALMIN", "CALMAX"):
                self._escrever(f"N,{c},indisponivel_na_simulacao")
            else:
                self._escrever(f"N,{c},comando_desconhecido")

    def _iniciar(self):
        self.estado = "EXECUTANDO"
        self.t_rot = 0.0
        self.rep = 0
        self._escrever(f"E,{self._ms()},ROTINA_INICIO,0.0")

    def _laco(self):
        dt = 0.02
        while self._vivo:
            with self._lock:
                if self.estado == "AGUARDANDO" and self.rotina and abs(self.forca) >= 5:
                    self._escrever(f"E,{self._ms()},GATILHO,{self.forca:.1f}")
                    self._iniciar()
                if self.estado == "EXECUTANDO":
                    amin, amax, per, reps, _ = self.rotina
                    self.t_rot += dt
                    self.ref = amin + (amax - amin) * 0.5 * (1 - math.cos(2 * math.pi * self.t_rot / per))
                    r = int(self.t_rot / per)
                    if r != self.rep:
                        self.rep = r
                        self._escrever(f"E,{self._ms()},ROTINA_REP,{r}.0")
                    if self.t_rot >= reps * per:
                        self.estado = "PARADO"
                        self._escrever(f"E,{self._ms()},ROTINA_FIM,{reps:.1f}")
                    erro = self.ref - self.ang
                    self.integral = max(-10, min(10, self.integral + erro * dt))
                    u = self.kp * erro + self.ki * self.integral - self.kd * self.w
                    self.pwm = int(max(-1023, min(1023, u)))
                else:
                    self.pwm = 0
                    self.integral = 0
                self.w += (150 * self.pwm / 1023 - self.w) / 0.06 * dt
                self.ang += self.w * dt
                if self.ang > 88 or self.ang < -8:
                    if self.estado in ("AGUARDANDO", "EXECUTANDO"):
                        self.estado = "EMERGENCIA"
                        self._escrever(f"E,{self._ms()},EMERG_LIMITE,0.0")
                self._escrever(f"T,{self._ms()},{self.estado},{self.ang + random.uniform(-.2, .2):.2f},"
                               f"{self.ref:.2f},{self.forca:.2f},{self.pwm},{self.rep}")
            time.sleep(dt)


# =============================================================================
#  Interface gráfica
# =============================================================================
class App(tk.Tk):
    def __init__(self, demo=False):
        super().__init__()
        self.demo = demo
        self.title("Exoesqueleto de cotovelo – Supervisão" + (" [DEMO]" if demo else ""))
        self.geometry("1280x820")
        self.minsize(1100, 700)

        self.fila_rx = queue.Queue()
        self.con = Conexao(self.fila_rx)
        n = int(JANELA_S * 50) + 50
        self.t = deque(maxlen=n)
        self.ang = deque(maxlen=n)
        self.ref = deque(maxlen=n)
        self.forca = deque(maxlen=n)
        self.pwm = deque(maxlen=n)
        self.csv_arquivo = None
        self.csv_escritor = None
        self.csv_ev_arquivo = None
        self.csv_ev_escritor = None
        self.ultimo_estado = None

        self._montar()
        self._atualizar_portas()
        self.after(30, self._processar_rx)
        self.after(100, self._atualizar_grafico)
        self.protocol("WM_DELETE_WINDOW", self._sair)

    # ------------------------------------------------------------------ layout
    def _montar(self):
        estilo = ttk.Style(self)
        estilo.configure("Parar.TButton", font=("Segoe UI", 14, "bold"), foreground="#b91c1c")
        estilo.configure("Iniciar.TButton", font=("Segoe UI", 12, "bold"))

        topo = ttk.Frame(self, padding=6)
        topo.pack(fill="x")
        ttk.Label(topo, text="Porta:").pack(side="left")
        self.cb_porta = ttk.Combobox(topo, width=14, state="readonly")
        self.cb_porta.pack(side="left", padx=4)
        ttk.Button(topo, text="↻", width=3, command=self._atualizar_portas).pack(side="left")
        self.bt_con = ttk.Button(topo, text="Conectar", command=self._conectar)
        self.bt_con.pack(side="left", padx=6)
        self.lb_estado = tk.Label(topo, text="DESCONECTADO", width=16, fg="white",
                                  bg="#374151", font=("Segoe UI", 12, "bold"))
        self.lb_estado.pack(side="left", padx=12)
        self.lb_valores = ttk.Label(topo, text="", font=("Consolas", 11))
        self.lb_valores.pack(side="left", padx=8)
        self.var_csv = tk.BooleanVar(value=False)
        ttk.Checkbutton(topo, text="Gravar CSV", variable=self.var_csv,
                        command=self._alternar_csv).pack(side="right")

        corpo = ttk.Frame(self)
        corpo.pack(fill="both", expand=True)
        # Painel esquerdo com barra de rolagem (cabe em telas menores)
        moldura = ttk.Frame(corpo, width=352)
        moldura.pack(side="left", fill="y")
        moldura.pack_propagate(False)
        fundo = ttk.Style(self).lookup("TFrame", "background") or None
        self.cv_esq = tk.Canvas(moldura, highlightthickness=0, bg=fundo)
        sb_esq = ttk.Scrollbar(moldura, orient="vertical", command=self.cv_esq.yview)
        self.cv_esq.configure(yscrollcommand=sb_esq.set)
        sb_esq.pack(side="right", fill="y")
        self.cv_esq.pack(side="left", fill="both", expand=True)
        esq = ttk.Frame(self.cv_esq, padding=6)
        janela_esq = self.cv_esq.create_window((0, 0), window=esq, anchor="nw")
        esq.bind("<Configure>",
                 lambda _e: self.cv_esq.configure(scrollregion=self.cv_esq.bbox("all")))
        self.cv_esq.bind("<Configure>",
                         lambda e: self.cv_esq.itemconfigure(janela_esq, width=e.width))

        def _roda(ev):
            if ev.num == 4:
                passo = -1
            elif ev.num == 5:
                passo = 1
            else:
                passo = -1 if ev.delta > 0 else 1
            self.cv_esq.yview_scroll(passo * 3, "units")

        def _liga_roda(_e):
            self.cv_esq.bind_all("<MouseWheel>", _roda)
            self.cv_esq.bind_all("<Button-4>", _roda)
            self.cv_esq.bind_all("<Button-5>", _roda)

        def _desliga_roda(_e):
            self.cv_esq.unbind_all("<MouseWheel>")
            self.cv_esq.unbind_all("<Button-4>")
            self.cv_esq.unbind_all("<Button-5>")

        moldura.bind("<Enter>", _liga_roda)
        moldura.bind("<Leave>", _desliga_roda)
        dir_ = ttk.Frame(corpo, padding=6)
        dir_.pack(side="left", fill="both", expand=True)

        # ---- Rotina de fisioterapia
        fr = ttk.LabelFrame(esq, text="Rotina de fisioterapia", padding=6)
        fr.pack(fill="x")
        self.cb_preset = ttk.Combobox(fr, values=list(PRESETS), state="readonly")
        self.cb_preset.current(0)
        self.cb_preset.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        self.cb_preset.bind("<<ComboboxSelected>>", self._aplicar_preset)
        self.e_rot = {}
        for i, (chave, rotulo) in enumerate((("ang_min", "Ângulo mínimo (°)"),
                                              ("ang_max", "Ângulo máximo (°)"),
                                              ("periodo", "Período de 1 ciclo (s)"),
                                              ("reps", "Repetições"))):
            ttk.Label(fr, text=rotulo).grid(row=i + 1, column=0, sticky="w")
            e = ttk.Entry(fr, width=8)
            e.grid(row=i + 1, column=1, sticky="e", pady=1)
            self.e_rot[chave] = e
        self.var_gatilho = tk.BooleanVar(value=False)
        ttk.Checkbutton(fr, text="Esperar força na célula de carga",
                        variable=self.var_gatilho).grid(row=5, column=0, columnspan=2, sticky="w")
        self.lb_vel = ttk.Label(fr, text="", foreground="#555", wraplength=300)
        self.lb_vel.grid(row=6, column=0, columnspan=2, sticky="w")
        # Limite de velocidade (comando VELMAX). Não fica salvo na ESP: ao
        # religar ela volta ao padrão de 4 °/s.
        linha_vel = ttk.Frame(fr)
        linha_vel.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        ttk.Label(linha_vel, text="Vel. máx. (°/s)").pack(side="left")
        self.e_velmax = ttk.Entry(linha_vel, width=4)
        self.e_velmax.insert(0, f"{VEL_MAX_PADRAO:g}")
        self.e_velmax.pack(side="left", padx=4)
        ttk.Button(linha_vel, text="Aplicar", width=6, command=self._aplicar_velmax).pack(side="left")
        ttk.Button(linha_vel, text="Padrão", width=6,
                   command=lambda: self._aplicar_velmax(VEL_MAX_PADRAO)).pack(side="left", padx=(2, 0))
        self.vel_max = VEL_MAX_PADRAO
        for e in self.e_rot.values():
            e.bind("<KeyRelease>", lambda _e: self._mostrar_vel())
        fr.columnconfigure(0, weight=1)
        self._aplicar_preset()

        ttk.Button(esq, text="▶  INICIAR ROTINA", style="Iniciar.TButton",
                   command=self._iniciar).pack(fill="x", pady=(6, 2), ipady=2)
        ttk.Button(esq, text="■  PARAR", style="Parar.TButton",
                   command=lambda: self._enviar("STOP")).pack(fill="x", pady=2, ipady=5)
        ttk.Button(esq, text="Reset da emergência",
                   command=lambda: self._enviar("RESET")).pack(fill="x", pady=2)

        # ---- Ajustes
        fa = ttk.LabelFrame(esq, text="Controle e calibração", padding=4)
        fa.pack(fill="x", pady=(6, 0))
        self.e_pid = {}
        for i, k in enumerate(("Kp", "Ki", "Kd", "ZM")):
            ttk.Label(fa, text=k).grid(row=0, column=i)
            e = ttk.Entry(fa, width=7)
            e.grid(row=1, column=i, padx=1)
            self.e_pid[k] = e
        for k, v in zip(("Kp", "Ki", "Kd", "ZM"), (10, 0, 0, 0)):
            self.e_pid[k].insert(0, str(v))
        ttk.Button(fa, text="Enviar ganhos", command=self._enviar_pid).grid(
            row=2, column=0, columnspan=4, sticky="ew", pady=3)
        ttk.Label(fa, text="Limiar de força (N)").grid(row=3, column=0, columnspan=2, sticky="w")
        self.e_limiar = ttk.Entry(fa, width=7)
        self.e_limiar.insert(0, "5")
        self.e_limiar.grid(row=3, column=2)
        ttk.Button(fa, text="OK", width=4,
                   command=lambda: self._enviar(f"LIMIAR,{self.e_limiar.get()}")).grid(row=3, column=3)
        botoes = (("Tara", "TARA"), ("Cal. 0° (reto)", "CALMIN"), ("Cal. 90°", "CALMAX"),
                  ("Ler config", "CFG"), ("Salvar na ESP", "SALVAR"), ("Padrão", "PADRAO"))
        for i, (txt, cmd) in enumerate(botoes):
            ttk.Button(fa, text=txt, command=lambda c=cmd: self._enviar(c)).grid(
                row=4 + i // 2, column=(i % 2) * 2, columnspan=2, sticky="ew", padx=1, pady=1)
        ttk.Label(fa, text="Peso conhecido (N)").grid(row=7, column=0, columnspan=2, sticky="w")
        self.e_peso = ttk.Entry(fa, width=7)
        self.e_peso.insert(0, "9.81")
        self.e_peso.grid(row=7, column=2)
        ttk.Button(fa, text="Cal.", width=4,
                   command=lambda: self._enviar(f"CALFORCA,{self.e_peso.get()}")).grid(row=7, column=3)

        # ---- Simulação
        # Só aparece quando a ESP está no modo simulação (sim=1 no I,BOOT / I,MODO)
        fs = ttk.LabelFrame(esq, text="Simulação (MODO_SIMULACAO=1)", padding=4)
        fs.pack(fill="x", pady=(6, 0))
        self.fs = fs
        self.var_forca = tk.DoubleVar(value=0)
        ttk.Label(fs, text="Força simulada (N)").grid(row=0, column=0, sticky="w")
        self.lb_forca_sim = ttk.Label(fs, text="0.0")
        self.lb_forca_sim.grid(row=0, column=1, sticky="e")
        ttk.Scale(fs, from_=-20, to=20, variable=self.var_forca,
                  command=lambda v: self.lb_forca_sim.config(text=f"{float(v):.1f}")).grid(
            row=1, column=0, columnspan=2, sticky="ew")
        ttk.Button(fs, text="Aplicar força", command=lambda: self._enviar(
            f"FORCA,{self.var_forca.get():.1f}")).grid(row=2, column=0, sticky="ew", padx=1)
        ttk.Button(fs, text="Soltar (0 N)", command=self._soltar_forca).grid(
            row=2, column=1, sticky="ew", padx=1)
        ttk.Button(fs, text="Forçar 130° (teste de limite)",
                   command=lambda: self._enviar("SIMPOS,130")).grid(
            row=3, column=0, columnspan=2, sticky="ew", pady=(3, 0))
        fs.columnconfigure(0, weight=1)
        fs.columnconfigure(1, weight=1)

        # ---- Medições temporais
        fm = ttk.LabelFrame(esq, text="Requisitos temporais", padding=4)
        fm.pack(fill="x", pady=(6, 0))
        self.fm = fm
        ttk.Button(fm, text="Ler estatísticas", command=self._pedir_stats).grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Button(fm, text="Zerar", command=lambda: self._enviar("ZERAR")).grid(row=0, column=2, columnspan=2, sticky="ew")
        ttk.Label(fm, text="Carga na comunic. (µs)").grid(row=1, column=0, columnspan=2, sticky="w")
        self.e_carga = ttk.Entry(fm, width=7)
        self.e_carga.insert(0, "0")
        self.e_carga.grid(row=1, column=2)
        ttk.Button(fm, text="OK", width=4,
                   command=lambda: self._enviar(f"CARGA,{self.e_carga.get()}")).grid(row=1, column=3)
        fm.columnconfigure(0, weight=1)

        # ---- Gráficos
        self.fig = Figure(figsize=(8, 5), dpi=100)
        self.ax1 = self.fig.add_subplot(311)
        self.ax2 = self.fig.add_subplot(312, sharex=self.ax1)
        self.ax3 = self.fig.add_subplot(313, sharex=self.ax1)
        (self.l_ang,) = self.ax1.plot([], [], label="Ângulo medido", color="#2563eb")
        (self.l_ref,) = self.ax1.plot([], [], "--", label="Referência", color="#f97316")
        (self.l_forca,) = self.ax2.plot([], [], color="#16a34a")
        (self.l_pwm,) = self.ax3.plot([], [], color="#7c3aed")
        self.ax1.set_ylabel("Ângulo (°)")
        self.ax1.set_ylim(-10, 130)
        self.ax1.legend(loc="upper left", fontsize=8)
        self.ax2.set_ylabel("Força (N)")
        self.ax3.set_ylabel("PWM")
        self.ax3.set_ylim(-1100, 1100)
        self.ax3.set_xlabel("Tempo (s)")
        for ax in (self.ax1, self.ax2, self.ax3):
            ax.grid(alpha=0.3)
        self.fig.tight_layout()
        self.canvas = FigureCanvasTkAgg(self.fig, master=dir_)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)

        # ---- Log e comando manual
        baixo = ttk.Frame(dir_)
        baixo.pack(fill="x")
        self.txt_log = tk.Text(baixo, height=6, font=("Consolas", 9))
        self.txt_log.pack(side="left", fill="both", expand=True)
        self.txt_log.tag_config("erro", foreground="#b91c1c")
        self.txt_log.tag_config("ok", foreground="#15803d")
        self.txt_log.tag_config("ev", foreground="#1d4ed8")
        sb = ttk.Scrollbar(baixo, command=self.txt_log.yview)
        sb.pack(side="left", fill="y")
        self.txt_log.config(yscrollcommand=sb.set)
        linha_cmd = ttk.Frame(dir_)
        linha_cmd.pack(fill="x", pady=(4, 0))
        ttk.Label(linha_cmd, text="Comando manual:").pack(side="left")
        self.e_cmd = ttk.Entry(linha_cmd)
        self.e_cmd.pack(side="left", fill="x", expand=True, padx=4)
        self.e_cmd.bind("<Return>", lambda _e: self._enviar_manual())
        ttk.Button(linha_cmd, text="Enviar", command=self._enviar_manual).pack(side="left")

    # ------------------------------------------------------------------ ações
    def _log(self, texto, tag=None):
        hora = datetime.now().strftime("%H:%M:%S")
        self.txt_log.insert("end", f"[{hora}] {texto}\n", tag)
        if int(self.txt_log.index("end-1c").split(".")[0]) > 600:
            self.txt_log.delete("1.0", "100.0")
        self.txt_log.see("end")

    def _atualizar_portas(self):
        portas = ["DEMO"] if self.demo else []
        if serial:
            portas += [rotulo for _p, rotulo in proto.listar_portas()]
        self.cb_porta["values"] = portas
        if portas and not self.cb_porta.get():
            self.cb_porta.current(0)

    def _conectar(self):
        if self.con.conectado:
            self.con.fechar()
            self.bt_con.config(text="Conectar")
            self._mostrar_estado("DESCONECTADO")
            self._log("Desconectado")
            return
        porta = proto.porta_do_texto(self.cb_porta.get())
        if not porta:
            messagebox.showwarning("Porta", "Selecione a porta serial da ESP32.")
            return
        canal = "demo" if porta == "DEMO" else proto.canal_da_porta(porta)
        if canal == "bt":
            self._log(f"Abrindo {porta} (Bluetooth): pode levar alguns segundos...")
            self.update_idletasks()
        try:
            self.con.abrir(porta, demo=(porta == "DEMO"))
        except Exception as e:
            dica = ("\n\nBluetooth: confira se a ESP32 está ligada e pareada, e use a porta "
                    "marcada como 'Bluetooth' (não a de 'entrada').") if canal == "bt" else ""
            messagebox.showerror("Erro ao abrir a porta", str(e) + dica)
            return
        self.bt_con.config(text="Desconectar")
        nome_canal = {"bt": "Bluetooth", "usb": "cabo USB", "rede": "rede"}.get(canal, "")
        self._log(f"Conectado em {porta} {('(' + nome_canal + ')') if nome_canal else ''}", "ok")
        self.title(f"Exoesqueleto - {porta} {nome_canal}".strip())
        self.t.clear(); self.ang.clear(); self.ref.clear(); self.forca.clear(); self.pwm.clear()
        self.after(1500, lambda: self._enviar("CFG"))

    def _enviar(self, linha):
        if not self.con.conectado:
            self._log("Não conectado", "erro")
            return
        if self.con.enviar(linha):
            self._log(f"→ {linha}")

    def _enviar_manual(self):
        linha = self.e_cmd.get().strip()
        if linha:
            self._enviar(linha)
            self.e_cmd.delete(0, "end")

    def _aplicar_preset(self, _evt=None):
        valores = PRESETS.get(self.cb_preset.get())
        if not valores:
            return
        for chave, v in zip(("ang_min", "ang_max", "periodo", "reps"), valores):
            self.e_rot[chave].delete(0, "end")
            self.e_rot[chave].insert(0, str(v))
        self._mostrar_vel()

    def _ler_rotina(self):
        try:
            amin = float(self.e_rot["ang_min"].get())
            amax = float(self.e_rot["ang_max"].get())
            per = float(self.e_rot["periodo"].get())
            reps = int(float(self.e_rot["reps"].get()))
        except ValueError:
            return None
        return amin, amax, per, reps

    def _mostrar_vel(self):
        r = self._ler_rotina()
        if not r or r[2] <= 0:
            self.lb_vel.config(text="")
            return
        vel = math.pi * (r[1] - r[0]) / r[2]
        media_min = 2 * (r[1] - r[0]) / r[2] * 60
        dur = r[2] * r[3]
        self.lb_vel.config(text=f"Média {media_min:.0f} °/min · pico {vel:.1f} °/s (máx. {self.vel_max:g}) · {dur/60:.1f} min",
                           foreground="#b91c1c" if vel > self.vel_max else "#555")

    def _mostrar_simulacao(self, mostrar):
        """A caixa de simulação só faz sentido com MODO_SIMULACAO=1."""
        visivel = bool(self.fs.winfo_manager())   # "pack" se está na tela, "" se escondida
        if mostrar and not visivel:
            self.fs.pack(fill="x", pady=(6, 0), before=self.fm)
        elif not mostrar and visivel:
            self.fs.pack_forget()

    def _aplicar_velmax(self, valor=None):
        try:
            v = float(self.e_velmax.get()) if valor is None else float(valor)
        except ValueError:
            messagebox.showwarning("Velocidade", "Digite um número (°/s).")
            return
        if not 1.0 <= v <= VEL_MAX_ABS:
            messagebox.showwarning("Velocidade", f"Use de 1 a {VEL_MAX_ABS:g} °/s.")
            return
        if v > VEL_MAX_PADRAO and not messagebox.askyesno(
                "Velocidade acima do padrão",
                f"Permitir rotinas com pico de até {v:g} °/s?\n\n"
                f"O padrão é {VEL_MAX_PADRAO:g} °/s. Teste primeiro SEM o braço.\n"
                "O limite volta ao padrão quando a ESP reiniciar."):
            return
        self._enviar(f"VELMAX,{v:g}")

    def _iniciar(self):
        r = self._ler_rotina()
        if not r:
            messagebox.showwarning("Rotina", "Preencha a rotina com números válidos.")
            return
        self._enviar(proto.cmd_start(*r, self.var_gatilho.get()))

    def _enviar_pid(self):
        try:
            v = [float(self.e_pid[k].get()) for k in ("Kp", "Ki", "Kd", "ZM")]
        except ValueError:
            messagebox.showwarning("PID", "Ganhos inválidos.")
            return
        self._enviar(proto.cmd_pid(*v))

    def _soltar_forca(self):
        self.var_forca.set(0)
        self.lb_forca_sim.config(text="0.0")
        self._enviar("FORCA,0")

    def _pedir_stats(self):
        self._stats = {}
        self._enviar("STATS")

    def _alternar_csv(self):
        if self.var_csv.get():
            nome = filedialog.asksaveasfilename(
                defaultextension=".csv",
                initialfile=datetime.now().strftime("ensaio_%Y%m%d_%H%M%S.csv"))
            if not nome:
                self.var_csv.set(False)
                return
            self.csv_arquivo = open(nome, "w", newline="")
            self.csv_escritor = csv.writer(self.csv_arquivo, delimiter=";")
            self.csv_escritor.writerow(["t_pc", "t_ms", "estado", "ang", "ref", "forca", "pwm", "rep", "pot_mv"])
            # Eventos, respostas e estatísticas vão para um segundo arquivo
            nome_ev = nome[:-4] + "_eventos.csv" if nome.lower().endswith(".csv") else nome + "_eventos.csv"
            self.csv_ev_arquivo = open(nome_ev, "w", newline="")
            self.csv_ev_escritor = csv.writer(self.csv_ev_arquivo, delimiter=";")
            self.csv_ev_escritor.writerow(["t_pc", "linha"])
            self._log(f"Gravando em {nome} (+ eventos)", "ok")
        else:
            self._fechar_csv()
            self._log("Gravação encerrada", "ok")

    def _fechar_csv(self):
        for arq in (self.csv_arquivo, self.csv_ev_arquivo):
            if arq:
                arq.close()
        self.csv_arquivo = self.csv_escritor = None
        self.csv_ev_arquivo = self.csv_ev_escritor = None

    def _mostrar_estado(self, estado):
        self.lb_estado.config(text=estado, bg=CORES_ESTADO.get(estado, "#374151"))

    # ------------------------------------------------------------ recepção
    def _processar_rx(self):
        try:
            for _ in range(400):
                tipo, conteudo = self.fila_rx.get_nowait()
                if tipo == "ERRO":
                    self._log(f"Erro na serial: {conteudo}", "erro")
                    self.con.fechar()
                    self.bt_con.config(text="Conectar")
                    self._mostrar_estado("DESCONECTADO")
                    continue
                self._tratar_linha(conteudo)
        except queue.Empty:
            pass
        self.after(30, self._processar_rx)

    def _tratar_linha(self, linha):
        msg = proto.interpretar(linha)
        if self.csv_ev_escritor and linha and not linha.startswith("T,"):
            self.csv_ev_escritor.writerow([f"{time.time():.3f}", linha])
        if isinstance(msg, proto.Telemetria):
            self.t.append(msg.t_ms / 1000.0)
            self.ang.append(msg.ang)
            self.ref.append(msg.ref)
            self.forca.append(msg.forca)
            self.pwm.append(msg.pwm)
            if msg.estado != self.ultimo_estado:
                self._mostrar_estado(msg.estado)
                self.ultimo_estado = msg.estado
            mv = "" if msg.pot_mv != msg.pot_mv else f"  pot {msg.pot_mv:5.0f} mV"
            self.lb_valores.config(text=f"ang {msg.ang:6.1f}°  ref {msg.ref:6.1f}°  "
                                        f"força {msg.forca:5.1f} N  pwm {msg.pwm:5d}  rep {msg.rep}{mv}")
            if self.csv_escritor:
                self.csv_escritor.writerow([f"{time.time():.3f}", msg.t_ms, msg.estado,
                                            msg.ang, msg.ref, msg.forca, msg.pwm, msg.rep, msg.pot_mv])
        elif isinstance(msg, proto.Evento):
            tag = "erro" if msg.nome.startswith("EMERG") else "ev"
            extra = f" ({msg.valor:.0f} µs)" if msg.nome.endswith("_US") else (
                f" ({msg.valor:g})" if msg.valor else "")
            self._log(f"EVENTO {msg.nome}{extra}", tag)
        elif isinstance(msg, proto.Resposta):
            if msg.ok:
                self._log(f"✓ {msg.comando} {msg.detalhe}", "ok")
                if msg.comando == "VELMAX" and msg.detalhe:
                    self.vel_max = float(msg.detalhe)
                    self.e_velmax.delete(0, "end")
                    self.e_velmax.insert(0, f"{self.vel_max:g}")
                    self._mostrar_vel()
            else:
                self._log(f"✗ {msg.comando} recusado: {msg.detalhe}", "erro")
        elif isinstance(msg, proto.Info):
            self._log(linha)
            if msg.tipo in ("BOOT", "MODO") and "sim" in msg.campos:
                self._mostrar_simulacao(msg.campos["sim"] == "1")
            if msg.tipo == "CFG":
                for k, chave in (("Kp", "kp"), ("Ki", "ki"), ("Kd", "kd"), ("ZM", "zm")):
                    if chave in msg.campos:
                        self.e_pid[k].delete(0, "end")
                        self.e_pid[k].insert(0, f"{float(msg.campos[chave]):g}")
                if "vel_max" in msg.campos:
                    self.vel_max = float(msg.campos["vel_max"])
                    self.e_velmax.delete(0, "end")
                    self.e_velmax.insert(0, f"{self.vel_max:g}")
                    self._mostrar_vel()
                if "limiar_n" in msg.campos:
                    self.e_limiar.delete(0, "end")
                    self.e_limiar.insert(0, f"{float(msg.campos['limiar_n']):g}")
        elif isinstance(msg, proto.Estatistica):
            self._log(self._formatar_stat(msg))
        elif linha:
            self._log(linha)

    @staticmethod
    def _formatar_stat(s):
        v = s.valores
        if s.nome.startswith("STACK_"):
            return f"  pilha livre {s.nome[6:]:<9} {v['livre_bytes']:>5.0f} B"
        if s.nome in ("RT1", "RT3", "RT3T"):
            return (f"  {s.nome}: n={v['n']:.0f}  último={v['ultimo_us']:.0f} µs  "
                    f"médio={v['medio_us']:.0f} µs  máx={v['max_us']:.0f} µs  mín={v['min_us']:.0f} µs")
        if s.nome == "CPU":
            return (f"  CPU: janela={v['janela_us']/1e6:.1f} s  controle={v['ocup_controle_pct']:.2f} %  "
                    f"comunicação={v['ocup_comunic_pct']:.2f} %")
        if s.nome == "BT":
            return (f"  BT: cliente {'conectado' if v['cliente'] else 'ausente'}  linhas enviadas="
                    f"{v['linhas_enviadas']:.0f}  falhas de envio={v['falhas_envio']:.0f}  "
                    f"comandos recebidos={v['comandos_recebidos']:.0f}")
        if s.nome == "COM":
            return (f"  COM: eventos perdidos={v['eventos_perdidos']:.0f}  linhas descartadas="
                    f"{v['linhas_descartadas']:.0f}  bordas de botão perdidas={v['botao_perdidos']:.0f}  "
                    f"telemetria={v['telem_enviadas']:.0f}  carga={v['carga_us']:.0f} µs")
        return (f"  {s.nome:<9} n={v['n']:<6.0f} T={v['T_us']/1000:.1f} ms  "
                f"per.méd={v['per_med']/1000:.3f} ms  jitter máx={v['jit_max']:.0f} µs  "
                f"p99={v['jit_p99']:.0f} µs  exec máx={v['exec_max']:.0f} µs  "
                f"resp máx={v['resp_max']:.0f} µs  deadlines perdidos={v['dl_perdidos']:.0f}")

    # ------------------------------------------------------------ gráfico
    def _atualizar_grafico(self):
        if self.t:
            t = list(self.t)
            t_fim = t[-1]
            self.l_ang.set_data(t, list(self.ang))
            self.l_ref.set_data(t, list(self.ref))
            self.l_forca.set_data(t, list(self.forca))
            self.l_pwm.set_data(t, list(self.pwm))
            self.ax1.set_xlim(max(0, t_fim - JANELA_S), max(JANELA_S, t_fim))
            f = list(self.forca)
            lo, hi = min(f + [-1]), max(f + [1])
            self.ax2.set_ylim(lo - 1, hi + 1)
            self.canvas.draw_idle()
        self.after(100, self._atualizar_grafico)

    def _sair(self):
        try:
            if self.con.conectado:
                self.con.enviar("STOP")
                time.sleep(0.05)
            self.con.fechar()
        finally:
            self._fechar_csv()
            self.destroy()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Interface do exoesqueleto")
    ap.add_argument("--demo", action="store_true", help="usa um dispositivo simulado (sem ESP32)")
    args = ap.parse_args()
    if serial is None and not args.demo:
        raise SystemExit("Instale o pyserial:  pip install pyserial  (ou rode com --demo)")
    App(demo=args.demo).mainloop()
