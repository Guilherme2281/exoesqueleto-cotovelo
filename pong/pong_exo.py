"""Simple Pong controlado pelo exoesqueleto (versão USB).

Inspirado no "Simple Pong" do projeto Exo Arm (IEEE UNSW): a raquete da direita
deixa de seguir o mouse e passa a seguir o braço do paciente.

O jogo SÓ LÊ a telemetria que o firmware já envia (T,...,ang,...,forca,...).
Ele nunca manda comandos de movimento para a ESP32: não precisa mudar nada no
firmware, e qualquer versão (rtos, rtos_1nucleo, superloop) funciona.

Duas formas de controlar a raquete:
  - Força (isométrico, recomendado): o exoesqueleto fica PARADO e o paciente
    empurra/puxa a célula de carga. Empurrar sobe a raquete, puxar desce.
  - Ângulo: o paciente move o cotovelo e o potenciômetro dá a posição.
    Com o motor parado, a redução do servo pode ser pesada para mover à mão.

O botão "Calibrar amplitude" mede, durante 5 s, a faixa que o paciente
consegue usar e estica essa faixa para a altura inteira da tela. Assim o jogo
se adapta à amplitude de cada paciente.

Adversário (raquete da esquerda):
  - CPU: segue a bola com velocidade limitada (nível).
  - Celular: o fisioterapeuta joga pelo navegador do celular, na mesma rede
    Wi-Fi do PC (ver servidor_celular.py). O endereço aparece na tela.

Uso:
  python pong_exo.py                 # escolhe a porta na janela
  python pong_exo.py --porta COM5
  python pong_exo.py --porta COM8          # mesma coisa pelo Bluetooth
  python pong_exo.py --porta COM5 --celular
  python pong_exo.py --demo          # sem ESP32: a raquete segue o mouse
"""
import argparse
import json
import os
import queue
import random
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import ttk, simpledialog

# Reaproveita o parser do protocolo da interface principal
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "interface"))
import protocolo as proto  # noqa: E402
from servidor_celular import ServidorCelular  # noqa: E402

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    serial = None

PASTA = os.path.dirname(os.path.abspath(__file__))
ARQ_RANKING = os.path.join(PASTA, "ranking.json")
ARQ_SESSOES_CSV = os.path.join(PASTA, "sessoes.csv")

LARG, ALT = 800, 480           # tamanho do campo (pixels)
RAQ_ALT, RAQ_LARG = 90, 12     # raquete
BOLA = 12                      # lado da bola
FPS = 60
V_FISIO = 9.0                  # velocidade máx. da raquete do fisioterapeuta (px/quadro)
DIFICULDADES = {               # velocidade inicial da bola, velocidade máx. da CPU (px/quadro)
    "Fácil": (4.0, 3.0),
    "Médio": (5.5, 4.5),
    "Difícil": (7.0, 6.5),
}


# =============================================================================
#  Leitura da telemetria (thread separada, guarda só o valor mais recente)
# =============================================================================
class Entrada:
    def __init__(self):
        self.s = None
        self.ang = None
        self.forca = None
        self.estado = "DESCONECTADO"
        self.t_ultima = 0.0
        self._vivo = False

    def abrir(self, porta):
        self.fechar()
        self.s = serial.serial_for_url(porta, baudrate=115200, timeout=0.1, write_timeout=1.0)
        self._vivo = True
        threading.Thread(target=self._ler, daemon=True).start()
        time.sleep(0.2)
        try:
            self.s.write(b"TELEM,1\n")   # garante a telemetria ligada (comando só de leitura)
        except Exception:
            pass   # porta que não aceita envio: o erro aparece como "sem sinal"

    def fechar(self):
        self._vivo = False
        if self.s:
            try:
                self.s.close()
            except Exception:
                pass
        self.s = None
        self.estado = "DESCONECTADO"

    def _ler(self):
        buf = b""
        while self._vivo:
            try:
                d = self.s.read(256)
            except Exception:
                self.estado = "DESCONECTADO"
                return
            if not d:
                continue
            buf += d
            while b"\n" in buf:
                linha, buf = buf.split(b"\n", 1)
                m = proto.interpretar(linha.decode("ascii", "ignore").strip())
                if isinstance(m, proto.Telemetria):
                    self.ang, self.forca, self.estado = m.ang, m.forca, m.estado
                    self.t_ultima = time.time()

    @property
    def viva(self):
        return self.s is not None and time.time() - self.t_ultima < 0.5


# =============================================================================
#  Ranking local (JSON). Mesmo formato que pode ir para um ranking online.
# =============================================================================
def carregar_ranking():
    try:
        with open(ARQ_RANKING, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def salvar_ranking(r):
    with open(ARQ_RANKING, "w", encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False, indent=1)


# =============================================================================
#  Jogo
# =============================================================================
class Pong(tk.Tk):
    def __init__(self, porta=None, demo=False, celular=False, porta_web=8080):
        super().__init__()
        self.title("Simple Pong - Exoesqueleto")
        self.resizable(False, False)
        self.demo = demo
        self.entrada = Entrada()
        self.ranking = carregar_ranking()
        self.servidor = ServidorCelular(porta_web)
        self.porta_web = porta_web

        # faixa do sinal que corresponde à tela inteira
        self.faixa = {"Força": [-10.0, 10.0], "Ângulo": [15.0, 85.0]}
        self.calibrando_ate = 0.0
        self.cal_min = self.cal_max = None
        self.y_filtrado = ALT / 2
        self.sessao = None             # sessão guiada em andamento (ver _sessao_*)

        self._montar()
        if celular:
            self.var_adv.set("Celular")
            self._trocar_adversario()
        self._novo_jogo(pausado=True)
        if porta:
            self.cb_porta.set(porta)
            self._conectar()
        self.after(int(1000 / FPS), self._quadro)
        self.protocol("WM_DELETE_WINDOW", self._sair)

    # ------------------------------------------------------------------ tela
    def _montar(self):
        topo = ttk.Frame(self, padding=4)
        topo.pack(fill="x")
        if not self.demo:
            ttk.Label(topo, text="Porta:").pack(side="left")
            portas = [rot for _p, rot in proto.listar_portas()] if serial else []
            self.cb_porta = ttk.Combobox(topo, values=portas, width=12)
            if portas:
                self.cb_porta.current(0)
            self.cb_porta.pack(side="left", padx=3)
            ttk.Button(topo, text="Conectar", command=self._conectar).pack(side="left")
        else:
            self.cb_porta = ttk.Combobox(topo)
            ttk.Label(topo, text="DEMO: a raquete segue o mouse").pack(side="left")

        ttk.Label(topo, text="  Controle:").pack(side="left")
        self.var_modo = tk.StringVar(value="Força")
        ttk.Combobox(topo, textvariable=self.var_modo, values=list(self.faixa), width=7,
                     state="readonly").pack(side="left")
        self.var_inv = tk.BooleanVar(value=False)
        ttk.Checkbutton(topo, text="Inverter", variable=self.var_inv,
                        command=self._inverter).pack(side="left", padx=(4, 0))
        ttk.Button(topo, text="Calibrar amplitude (5 s)", command=self._calibrar).pack(side="left", padx=4)
        ttk.Label(topo, text="Adversário:").pack(side="left")
        self.var_adv = tk.StringVar(value="CPU")
        cb_adv = ttk.Combobox(topo, textvariable=self.var_adv, values=("CPU", "Celular"), width=7,
                              state="readonly")
        cb_adv.pack(side="left")
        cb_adv.bind("<<ComboboxSelected>>", lambda _e: self._trocar_adversario())
        ttk.Label(topo, text="Nível:").pack(side="left")
        self.var_nivel = tk.StringVar(value="Fácil")
        ttk.Combobox(topo, textvariable=self.var_nivel, values=list(DIFICULDADES), width=7,
                     state="readonly").pack(side="left")
        ttk.Label(topo, text="Duração (s):").pack(side="left", padx=(6, 0))
        self.e_dur = ttk.Entry(topo, width=4)
        self.e_dur.insert(0, "60")
        self.e_dur.pack(side="left")
        ttk.Button(topo, text="▶ Jogar", command=lambda: self._novo_jogo(pausado=False)).pack(side="left", padx=4)
        ttk.Button(topo, text="Ranking", command=self._mostrar_ranking).pack(side="left")

        linha2 = ttk.Frame(self, padding=(4, 0, 4, 4))
        linha2.pack(fill="x")
        ttk.Label(linha2, text="Paciente:").pack(side="left")
        self.e_nome = ttk.Entry(linha2, width=18)
        self.e_nome.pack(side="left", padx=3)
        self.bt_sessao = ttk.Button(linha2, text="Sessão de jogo...", command=self._sessao_dialogo)
        self.bt_sessao.pack(side="left", padx=6)
        self.lb_celular = ttk.Label(linha2, text="", foreground="#b45309", font=("Segoe UI", 10, "bold"))
        self.lb_celular.pack(side="left", padx=10)

        self.cv = tk.Canvas(self, width=LARG, height=ALT, bg="#0f172a", highlightthickness=0)
        self.cv.pack()
        for y in range(0, ALT, 24):
            self.cv.create_line(LARG / 2, y, LARG / 2, y + 12, fill="#334155", width=3)
        self.raq_cpu = self.cv.create_rectangle(0, 0, 0, 0, fill="#94a3b8", outline="")
        self.raq_jog = self.cv.create_rectangle(0, 0, 0, 0, fill="#22c55e", outline="")
        self.bola = self.cv.create_rectangle(0, 0, 0, 0, fill="white", outline="")
        self.tx_placar = self.cv.create_text(LARG / 2, 30, fill="white", font=("Consolas", 22, "bold"))
        self.tx_info = self.cv.create_text(LARG / 2, ALT - 16, fill="#94a3b8", font=("Consolas", 10))
        self.tx_msg = self.cv.create_text(LARG / 2, ALT / 2 - 60, fill="#fbbf24",
                                          font=("Segoe UI", 16, "bold"), justify="center")
        # barra lateral com o sinal bruto (ajuda a ver a amplitude usada)
        self.barra = self.cv.create_rectangle(LARG - 6, 0, LARG, 0, fill="#38bdf8", outline="")

    # ------------------------------------------------------------ adversário
    def _trocar_adversario(self):
        if self.var_adv.get() == "Celular":
            if self.servidor._srv is None:
                try:
                    self.servidor.iniciar()
                except OSError as e:
                    self.cv.itemconfig(self.tx_msg, text=f"Não abriu o servidor na porta {self.porta_web}:\n{e}")
                    self.var_adv.set("CPU")
                    return
            self.lb_celular.config(text=f"Fisioterapeuta: abra {self.servidor.url} no celular (mesma rede Wi-Fi)")
        else:
            self.lb_celular.config(text="")

    def _contra_celular(self):
        return self.var_adv.get() == "Celular"

    # -------------------------------------------------------------- conexão
    def _conectar(self):
        try:
            self.entrada.abrir(proto.porta_do_texto(self.cb_porta.get()))
        except Exception as e:
            self.cv.itemconfig(self.tx_msg, text=f"Erro ao abrir a porta:\n{e}")

    # ------------------------------------------------------------- entrada
    def _sinal_bruto(self):
        """Valor atual do sensor escolhido (ou do mouse no demo)."""
        if self.demo:
            y = self.winfo_pointery() - self.cv.winfo_rooty()
            lo, hi = self.faixa[self.var_modo.get()]
            return hi - (min(max(y, 0), ALT) / ALT) * (hi - lo)
        if not self.entrada.viva:
            return None
        v = self.entrada.forca if self.var_modo.get() == "Força" else self.entrada.ang
        return -v if self.var_inv.get() else v

    def _inverter(self):
        """Inverte o sentido do sinal: a faixa calibrada é espelhada junto."""
        for modo, (lo, hi) in self.faixa.items():
            self.faixa[modo] = [-hi, -lo]

    def _calibrar(self):
        self.cal_min = self.cal_max = None
        self.calibrando_ate = time.time() + 5.0

    def _posicao_raquete(self):
        v = self._sinal_bruto()
        if v is None:
            return self.y_filtrado
        modo = self.var_modo.get()
        if time.time() < self.calibrando_ate:
            self.cal_min = v if self.cal_min is None else min(self.cal_min, v)
            self.cal_max = v if self.cal_max is None else max(self.cal_max, v)
        elif self.cal_min is not None:
            if self.cal_max - self.cal_min > (2.0 if modo == "Força" else 5.0):
                self.faixa[modo] = [self.cal_min, self.cal_max]
            self.cal_min = self.cal_max = None
        lo, hi = self.faixa[modo]
        frac = (v - lo) / (hi - lo) if hi != lo else 0.5
        frac = min(max(frac, 0.0), 1.0)
        # valor maior (mais força / mais flexão) = raquete mais alta
        alvo = (1.0 - frac) * (ALT - RAQ_ALT) + RAQ_ALT / 2
        self.y_filtrado += 0.35 * (alvo - self.y_filtrado)   # filtro passa-baixa
        self.uso_min = min(self.uso_min, v)
        self.uso_max = max(self.uso_max, v)
        return self.y_filtrado

    # ---------------------------------------------------------------- jogo
    def _novo_jogo(self, pausado):
        v0, self.v_cpu = DIFICULDADES[self.var_nivel.get()]
        self.v0 = v0
        self.pontos_jog = self.pontos_cpu = 0
        self.rebatidas = self.seq = self.seq_max = 0
        self.uso_min, self.uso_max = float("inf"), float("-inf")
        self.y_cpu = ALT / 2
        try:
            self.duracao = max(10, float(self.e_dur.get()))
        except ValueError:
            self.duracao = 60
        self.pausado = pausado
        self.t_inicio = time.time()
        self.t_pausa = 0.0
        self._sacar(direcao=random.choice((-1, 1)))
        self.cv.itemconfig(self.tx_msg, text="" if not pausado else
                           "Escolha o controle, calibre a amplitude\ne clique em ▶ Jogar")

    def _sacar(self, direcao):
        self.bx, self.by = LARG / 2, random.uniform(ALT * 0.25, ALT * 0.75)
        ang = random.uniform(-0.6, 0.6)
        self.vx = direcao * self.v0
        self.vy = self.v0 * ang

    def _quadro(self):
        y_jog = self._posicao_raquete()
        if self._contra_celular() and self.servidor.conectado:   # raquete do fisio também com o jogo parado
            self._mover_fisio()
        conectado = self.demo or self.entrada.viva
        estado = "DEMO" if self.demo else self.entrada.estado
        sem_celular = self._contra_celular() and not self.servidor.conectado
        travado = estado in ("EMERGENCIA",) or not conectado or sem_celular

        if not self.pausado and not travado:
            self._fisica(y_jog)
            if time.time() - self.t_inicio >= self.duracao:
                self._fim_de_jogo()
        elif travado and not self.pausado:
            self.t_inicio += 1 / FPS   # tempo não corre com o sinal perdido

        # desenho
        xj = LARG - 30
        self.cv.coords(self.raq_jog, xj, y_jog - RAQ_ALT / 2, xj + RAQ_LARG, y_jog + RAQ_ALT / 2)
        self.cv.coords(self.raq_cpu, 30 - RAQ_LARG, self.y_cpu - RAQ_ALT / 2, 30, self.y_cpu + RAQ_ALT / 2)
        self.cv.coords(self.bola, self.bx - BOLA / 2, self.by - BOLA / 2, self.bx + BOLA / 2, self.by + BOLA / 2)
        self.cv.coords(self.barra, LARG - 6, y_jog, LARG, ALT)
        self.cv.itemconfig(self.tx_placar, text=f"{self.pontos_cpu}   {self.pontos_jog}")
        resta = max(0, self.duracao - (time.time() - self.t_inicio)) if not self.pausado else self.duracao
        lo, hi = self.faixa[self.var_modo.get()]
        un = "N" if self.var_modo.get() == "Força" else "°"
        cal = "  CALIBRANDO: use toda a amplitude!" if time.time() < self.calibrando_ate else ""
        self.cv.itemconfig(self.tx_info, text=(
            f"{estado}  |  tempo {resta:4.0f} s  |  rebatidas {self.rebatidas}  |  "
            f"faixa {lo:.1f} a {hi:.1f} {un}{cal}"))
        if travado and not self.pausado:
            self.cv.itemconfig(self.tx_msg, text="Sem sinal do exoesqueleto" if not conectado
                               else "EMERGÊNCIA: jogo pausado" if estado == "EMERGENCIA"
                               else "Sem sinal do celular do fisioterapeuta")
        elif not self.pausado and self.cv.itemcget(self.tx_msg, "text").startswith(("Sem sinal", "EMERG")):
            self.cv.itemconfig(self.tx_msg, text="")
        if self._contra_celular():
            self._publicar_estado(y_jog, resta)
        self.after(int(1000 / FPS), self._quadro)

    def _mover_fisio(self):
        """Raquete do fisioterapeuta vai até a posição pedida pelo celular com
        velocidade limitada: atrasos da rede não fazem a raquete pular."""
        alvo = min(max(self.servidor.y_celular * ALT, RAQ_ALT / 2), ALT - RAQ_ALT / 2)
        d = alvo - self.y_cpu
        self.y_cpu += max(-V_FISIO, min(V_FISIO, d))

    def _publicar_estado(self, y_jog, resta):
        """Estado do jogo para o celular (coordenadas normalizadas 0..1)."""
        self.servidor.estado = {
            "bx": self.bx / LARG, "by": self.by / ALT, "y_pac": y_jog / ALT,
            "y_fisio": self.y_cpu / ALT, "p_fisio": self.pontos_cpu, "p_pac": self.pontos_jog, "resta": resta,
            "rebatidas": self.rebatidas, "pausado": self.pausado,
            "nome": self.e_nome.get().strip(), "msg": self.cv.itemcget(self.tx_msg, "text"),
        }

    def _fisica(self, y_jog):
        self.bx += self.vx
        self.by += self.vy
        if self.by < BOLA / 2 or self.by > ALT - BOLA / 2:            # paredes
            self.vy = -self.vy
            self.by = min(max(self.by, BOLA / 2), ALT - BOLA / 2)
        if self._contra_celular():
            pass   # fisioterapeuta: movida em _quadro por _mover_fisio()
        else:
            # CPU segue a bola com velocidade limitada (dificuldade)
            alvo = self.by if self.vx < 0 else ALT / 2
            d = alvo - self.y_cpu
            self.y_cpu += max(-self.v_cpu, min(self.v_cpu, d))
        # raquete do jogador
        xj = LARG - 30
        if self.vx > 0 and xj <= self.bx + BOLA / 2 <= xj + RAQ_LARG + abs(self.vx):
            if abs(self.by - y_jog) <= RAQ_ALT / 2 + BOLA / 2:
                self._rebater(y_jog, -1)
                self.rebatidas += 1
                self.seq += 1
                self.seq_max = max(self.seq_max, self.seq)
        # raquete da CPU
        if self.vx < 0 and 30 - RAQ_LARG - abs(self.vx) <= self.bx - BOLA / 2 <= 30:
            if abs(self.by - self.y_cpu) <= RAQ_ALT / 2 + BOLA / 2:
                self._rebater(self.y_cpu, +1)
        # pontos
        if self.bx > LARG:
            self.pontos_cpu += 1
            self.seq = 0
            self._sacar(-1)
        elif self.bx < 0:
            self.pontos_jog += 1
            self._sacar(+1)

    def _rebater(self, y_raquete, direcao):
        # o ponto de contato muda o ângulo; cada rebatida acelera 5 %
        rel = (self.by - y_raquete) / (RAQ_ALT / 2)
        vel = min(abs(self.vx) * 1.05, 14.0)
        self.vx = direcao * vel
        self.vy = vel * 0.75 * rel

    def _dados_partida(self, nome):
        modo = self.var_modo.get()
        un = "N" if modo == "Força" else "°"
        amp = (self.uso_max - self.uso_min) if self.uso_max > self.uso_min else 0.0
        adv = "Fisio" if self._contra_celular() else "CPU"
        return {
            "nome": nome, "data": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "modo": modo, "adversario": adv, "nivel": self.var_nivel.get(),
            "duracao_s": self.duracao,
            "pontos": self.pontos_jog, "pontos_cpu": self.pontos_cpu,
            "rebatidas": self.rebatidas, "seq_max": self.seq_max,
            "amplitude": round(amp, 2), "unidade": un,
        }

    def _fim_de_jogo(self):
        self.pausado = True
        d = self._dados_partida(self.e_nome.get().strip())
        resumo = (f"Fim! Paciente {d['pontos']} x {d['pontos_cpu']} {d['adversario']}\n"
                  f"rebatidas {d['rebatidas']}  |  sequência máx. {d['seq_max']}  |  "
                  f"amplitude usada {d['amplitude']:.1f} {d['unidade']}")
        self.cv.itemconfig(self.tx_msg, text=resumo)
        if self.sessao is not None:          # sessão guiada: registra e segue sozinha
            self._sessao_fim_partida(d)
            return
        nome = simpledialog.askstring("Ranking", resumo + "\n\nNome do paciente (vazio = não salvar):",
                                      parent=self, initialvalue=d["nome"])
        if nome:
            d["nome"] = nome.strip()
            self.ranking.append(d)
            salvar_ranking(self.ranking)
            self._mostrar_ranking()

    # --------------------------------------------------------- sessão guiada
    def _sessao_dialogo(self):
        if self.sessao is not None:          # botão vira "Parar sessão"
            self._sessao_parar("Sessão interrompida.")
            return
        jan = tk.Toplevel(self)
        jan.title("Sessão de jogo")
        jan.resizable(False, False)
        campos = {}
        for i, (chave, rotulo, padrao) in enumerate((
                ("nome", "Paciente", self.e_nome.get().strip()),
                ("partidas", "Número de partidas", "3"),
                ("duracao", "Duração de cada partida (s)", "45"),
                ("descanso", "Descanso entre partidas (s)", "20"))):
            ttk.Label(jan, text=rotulo).grid(row=i, column=0, sticky="w", padx=8, pady=3)
            e = ttk.Entry(jan, width=18)
            e.insert(0, padrao)
            e.grid(row=i, column=1, padx=8, pady=3)
            campos[chave] = e
        var_cal = tk.BooleanVar(value=True)
        ttk.Checkbutton(jan, text="Calibrar a amplitude no início (5 s)", variable=var_cal).grid(
            row=4, column=0, columnspan=2, sticky="w", padx=8)
        ttk.Label(jan, foreground="#555", wraplength=330, text=(
            "Usa o controle, o adversário e o nível escolhidos na janela principal. "
            "Cada partida é salva no ranking e o resumo vai para pong/sessoes.csv.")).grid(
            row=5, column=0, columnspan=2, padx=8, pady=4)

        def iniciar():
            try:
                cfg = {"nome": campos["nome"].get().strip() or "Paciente",
                       "partidas": max(1, int(campos["partidas"].get())),
                       "duracao": max(10, float(campos["duracao"].get())),
                       "descanso": max(0, float(campos["descanso"].get())),
                       "calibrar": var_cal.get()}
            except ValueError:
                return
            jan.destroy()
            self._sessao_iniciar(cfg)

        ttk.Button(jan, text="▶ Começar sessão", command=iniciar).grid(row=6, column=0, columnspan=2, pady=8)

    def _sessao_iniciar(self, cfg):
        self.sessao = dict(cfg, atual=0, resultados=[], t_ini=datetime.now())
        self.e_nome.delete(0, "end")
        self.e_nome.insert(0, cfg["nome"])
        self.e_dur.delete(0, "end")
        self.e_dur.insert(0, f"{cfg['duracao']:g}")
        self.bt_sessao.config(text="■ Parar sessão")
        if cfg["calibrar"]:
            self._calibrar()
            self._sessao_aviso("CALIBRAÇÃO\nUse toda a amplitude que conseguir", 6, self._sessao_proxima)
        else:
            self._sessao_proxima()

    def _sessao_aviso(self, texto, segundos, depois):
        """Mostra um texto com contagem regressiva e chama 'depois' no fim."""
        if self.sessao is None:
            return
        if segundos <= 0:
            depois()
            return
        self.cv.itemconfig(self.tx_msg, text=f"{texto}\n{segundos:.0f}")
        self.after(1000, lambda: self._sessao_aviso(texto, segundos - 1, depois))

    def _sessao_proxima(self):
        if self.sessao is None:
            return
        self.sessao["atual"] += 1
        n, tot = self.sessao["atual"], self.sessao["partidas"]
        self._novo_jogo(pausado=True)
        self._sessao_aviso(f"Partida {n} de {tot}\nPrepare-se!", 3,
                           lambda: self._novo_jogo(pausado=False))

    def _sessao_fim_partida(self, d):
        s = self.sessao
        d["partida"] = s["atual"]
        s["resultados"].append(d)
        self.ranking.append(dict(d))
        salvar_ranking(self.ranking)
        if s["atual"] >= s["partidas"]:
            self._sessao_concluir()
        else:
            self._sessao_aviso(f"Partida {s['atual']}: {d['rebatidas']} rebatidas\nDescanse",
                               s["descanso"], self._sessao_proxima)

    def _sessao_parar(self, motivo):
        self.sessao = None
        self.pausado = True
        self.bt_sessao.config(text="Sessão de jogo...")
        self.cv.itemconfig(self.tx_msg, text=motivo)

    def _sessao_concluir(self):
        s = self.sessao
        res = s["resultados"]
        self._sessao_parar("Sessão concluída!")
        # grava todas as partidas em pong/sessoes.csv
        import csv
        novo = not os.path.exists(ARQ_SESSOES_CSV)
        with open(ARQ_SESSOES_CSV, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f, delimiter=";")
            if novo:
                w.writerow(["inicio_sessao", "nome", "partida", "modo", "adversario", "nivel",
                            "duracao_s", "rebatidas", "seq_max", "pontos", "pontos_adversario",
                            "amplitude", "unidade"])
            for d in res:
                w.writerow([s["t_ini"].strftime("%Y-%m-%d %H:%M"), d["nome"], d["partida"], d["modo"],
                            d["adversario"], d["nivel"], d["duracao_s"], d["rebatidas"], d["seq_max"],
                            d["pontos"], d["pontos_cpu"], d["amplitude"], d["unidade"]])
        # janela de resumo
        jan = tk.Toplevel(self)
        jan.title(f"Resumo da sessão - {s['nome']}")
        cols = ("partida", "rebatidas", "seq_max", "pontos", "pontos_cpu", "amplitude")
        tv = ttk.Treeview(jan, columns=cols, show="headings", height=min(10, len(res)))
        for c, t in zip(cols, ("Partida", "Rebatidas", "Seq. máx.", "Pontos", "Pontos adv.", "Amplitude")):
            tv.heading(c, text=t)
            tv.column(c, width=95, anchor="center")
        for d in res:
            tv.insert("", "end", values=(d["partida"], d["rebatidas"], d["seq_max"], d["pontos"],
                                         d["pontos_cpu"], f"{d['amplitude']} {d['unidade']}"))
        tv.pack(padx=8, pady=8)
        tot = sum(d["rebatidas"] for d in res)
        amp = max(d["amplitude"] for d in res)
        evol = res[-1]["rebatidas"] - res[0]["rebatidas"] if len(res) > 1 else 0
        ttk.Label(jan, font=("Segoe UI", 11), text=(
            f"Total de rebatidas: {tot}   |   média por partida: {tot / len(res):.1f}\n"
            f"Maior amplitude usada: {amp} {res[0]['unidade']}   |   "
            f"evolução (última - primeira): {evol:+d} rebatidas\n"
            f"Salvo em {os.path.basename(ARQ_SESSOES_CSV)}")).pack(padx=8, pady=(0, 8))

    def _mostrar_ranking(self):
        jan = tk.Toplevel(self)
        jan.title("Ranking")
        cols = ("nome", "data", "modo", "adversario", "nivel", "rebatidas", "pontos", "seq_max", "amplitude")
        tv = ttk.Treeview(jan, columns=cols, show="headings", height=15)
        for c in cols:
            tv.heading(c, text=c)
            tv.column(c, width=90 if c != "data" else 120)
        ordenado = sorted(self.ranking, key=lambda r: (r["rebatidas"], r["pontos"]), reverse=True)
        for r in ordenado[:50]:
            tv.insert("", "end", values=[r.get(c, "") for c in cols[:-1]] + [f"{r['amplitude']} {r['unidade']}"])
        tv.pack(fill="both", expand=True)

    def _sair(self):
        self.entrada.fechar()
        self.servidor.parar()
        self.destroy()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Simple Pong controlado pelo exoesqueleto")
    ap.add_argument("--porta", help="porta serial da ESP32 (ex.: COM5)")
    ap.add_argument("--demo", action="store_true", help="sem ESP32: a raquete segue o mouse")
    ap.add_argument("--celular", action="store_true", help="adversário = fisioterapeuta pelo celular")
    ap.add_argument("--porta-web", type=int, default=8080, help="porta do servidor para o celular")
    a = ap.parse_args()
    if serial is None and not a.demo:
        sys.exit("Instale o pyserial:  pip install pyserial  (ou rode com --demo)")
    Pong(porta=a.porta, demo=a.demo, celular=a.celular, porta_web=a.porta_web).mainloop()
