"""Ensaios temporais automáticos (tudo medido pela própria ESP32).

Grave na placa a versão desejada (ambiente rtos, rtos_1nucleo ou superloop),
feche o Monitor Serial / a interface e rode, por exemplo:

  # RT2 / comparação: 10 min sem rotina, com telemetria
  python ensaio.py --porta COM5 temporal --cenario telemetria --duracao 600

  # mesmo ensaio com carga artificial de 8 ms na comunicação
  python ensaio.py --porta COM5 temporal --cenario carga8ms --carga 8000 --duracao 600

  # com o motor executando uma rotina (segure o dead man o tempo todo)
  python ensaio.py --porta COM5 temporal --cenario rotina --rotina 15,40,60,10 --duracao 600

  # RT3: soltar o dead man 30 vezes (o script pede cada ação)
  python ensaio.py --porta COM5 rt3 --n 30

  # RT1: apertar a célula de carga 20 vezes (precisa de TARA e CALFORCA antes)
  python ensaio.py --porta COM5 rt1 --n 20

  # tabela comparando tudo o que já foi gravado
  python ensaio.py comparar

Cabo ou Bluetooth: use a porta correspondente (ex.: COM5 = cabo, COM8 =
Bluetooth). O canal é detectado e gravado junto com os resultados, então dá
para comparar o efeito do Bluetooth nos tempos de cada versão.

Os resultados são acrescentados em resultados/estatisticas.csv (STATS) e
resultados/amostras_rt.csv (cada latência RT1/RT3 medida). Rode o mesmo
cenário em cada versão para comparar.
"""
import argparse
import csv
import os
import sys
import time
from datetime import datetime

import protocolo as proto

PASTA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "resultados")
ARQ_STATS = os.path.join(PASTA, "estatisticas.csv")
ARQ_AMOSTRAS = os.path.join(PASTA, "amostras_rt.csv")


# =============================================================================
#  Conexão simples (sem interface gráfica)
# =============================================================================
class Placa:
    def __init__(self, porta):
        import serial
        # serial_for_url aceita "COM5", "/dev/ttyUSB0" e também "socket://host:porta" (emulador)
        print(f"Abrindo {porta}...", flush=True)
        # write_timeout: numa porta Bluetooth de "entrada" a escrita trava para sempre.
        self.s = serial.serial_for_url(porta, baudrate=115200, timeout=0.05,
                                       write_timeout=2.0, do_not_open=True)
        try:   # não reinicia a ESP ao abrir a porta (DTR/RTS em repouso)
            self.s.dtr = False
            self.s.rts = False
        except Exception:
            pass
        try:
            self.s.open()
        except serial.SerialException as e:
            raise SystemExit(f"Não abriu {porta}: {e}\n"
                             "Feche a interface / Monitor Serial / Pong e confira a porta com:\n"
                             "  python -m serial.tools.list_ports -v")
        self.buf = b""
        time.sleep(0.3)
        self.s.reset_input_buffer()
        print("Porta aberta, perguntando a configuração à placa (CFG)...", flush=True)

    def linhas(self, segundos):
        """Lê durante 'segundos' e devolve as linhas recebidas."""
        fim = time.time() + segundos
        saida = []
        while time.time() < fim:
            d = self.s.read(512)
            if d:
                self.buf += d
                while b"\n" in self.buf:
                    l, self.buf = self.buf.split(b"\n", 1)
                    saida.append(l.decode("ascii", "ignore").strip())
        return saida

    def enviar(self, cmd):
        import serial
        try:
            self.s.write((cmd + "\n").encode())
        except serial.SerialTimeoutException:
            raise SystemExit("A porta não aceita escrita (porta Bluetooth de 'entrada'?). "
                             "Use a porta do cabo ou a porta Bluetooth de SAÍDA.")

    def comando(self, cmd, espera=1.0):
        """Envia e espera a resposta A/N do comando. Devolve (ok, linhas)."""
        self.enviar(cmd)
        nome = cmd.split(",")[0].upper()
        fim = time.time() + espera + 3
        todas = []
        while time.time() < fim:
            for l in self.linhas(0.1):
                todas.append(l)
                m = proto.interpretar(l)
                if isinstance(m, proto.Resposta) and m.comando == nome:
                    if m.ok:
                        todas += self.linhas(0.2)
                    return m.ok, todas
        return False, todas

    def esperar_evento(self, nomes, timeout):
        fim = time.time() + timeout
        while time.time() < fim:
            for l in self.linhas(0.1):
                m = proto.interpretar(l)
                if isinstance(m, proto.Evento) and m.nome in nomes:
                    return m
        return None

    def estado(self):
        """Estado atual pela telemetria (liga a telemetria se preciso)."""
        for l in self.linhas(0.5):
            m = proto.interpretar(l)
            if isinstance(m, proto.Telemetria):
                return m.estado
        return None

    def info_modo(self):
        ok, ls = self.comando("CFG")
        if not ok:   # pode estar terminando o boot: tenta mais uma vez
            ok, ls = self.comando("CFG")
        if not ok:
            if ls:
                print("Recebido da porta (últimas linhas):")
                for l in ls[-8:]:
                    print("   ", l)
            else:
                print("Nenhum byte recebido da porta em 8 s.")
            raise SystemExit("A placa não respondeu ao CFG. Confira se a porta é a da ESP "
                             "(python -m serial.tools.list_ports -v), se o firmware foi gravado "
                             "e se nenhum outro programa está usando a porta.")
        for l in ls:
            m = proto.interpretar(l)
            if isinstance(m, proto.Info) and m.tipo == "MODO":
                return m.campos
        return {}


def anexar_csv(arquivo, cabecalho, linhas):
    os.makedirs(PASTA, exist_ok=True)
    novo = not os.path.exists(arquivo)
    with open(arquivo, "a", newline="") as f:
        w = csv.writer(f, delimiter=";")
        if novo:
            w.writerow(cabecalho)
        w.writerows(linhas)


def ler_stats(placa):
    ok, ls = placa.comando("STATS", espera=2)
    if not ok:
        motivo = [l for l in ls if l.startswith("N,STATS")]
        raise SystemExit(f"STATS recusado: {motivo}")
    return [proto.interpretar(l) for l in ls if l.startswith("S,")]


def imprimir_resumo(stats):
    for s in stats:
        if not isinstance(s, proto.Estatistica):
            continue
        v = s.valores
        if "T_us" in v:
            print(f"  {s.nome:<9} n={v['n']:<7.0f} per.méd={v['per_med']:8.1f} µs  "
                  f"jitter máx={v['jit_max']:6.0f} µs  p99={v['jit_p99']:5.0f} µs  "
                  f"exec máx={v['exec_max']:6.0f} µs  resp máx={v['resp_max']:6.0f} µs  "
                  f"deadlines perdidos={v['dl_perdidos']:.0f}")
        elif s.nome in ("RT1", "RT3", "RT3T") and v["n"] > 0:
            print(f"  {s.nome:<9} n={v['n']:.0f}  médio={v['medio_us']:.0f} µs  máx={v['max_us']:.0f} µs")
        elif s.nome == "CPU":
            print(f"  CPU       controle={v['ocup_controle_pct']:.2f} %  comunicação={v['ocup_comunic_pct']:.2f} %")
        elif s.nome == "BT":
            print(f"  BT        cliente={'sim' if v['cliente'] else 'não'}  linhas enviadas="
                  f"{v['linhas_enviadas']:.0f}  falhas de envio={v['falhas_envio']:.0f}")
        elif s.nome == "COM":
            print(f"  COM       eventos perdidos={v['eventos_perdidos']:.0f}  linhas descartadas="
                  f"{v['linhas_descartadas']:.0f}  bordas perdidas={v['botao_perdidos']:.0f}")


# =============================================================================
#  Ensaios
# =============================================================================
def ensaio_temporal(a):
    p = Placa(a.porta)
    modo = p.info_modo()
    exec_ = modo.get("exec", "?")
    nucleo = modo.get("nucleo_comunic", "?")
    canal = proto.canal_da_porta(a.porta)
    print(f"Versão na placa: {exec_} (núcleo da comunicação: {nucleo}) | canal: {canal}")
    if p.estado() in ("EXECUTANDO", "AGUARDANDO"):
        p.comando("STOP")
    p.comando(f"TELEM,{0 if a.sem_telemetria else 1}")
    p.comando(f"CARGA,{a.carga}")
    if a.rotina:
        amin, amax, per, reps = a.rotina.split(",")
        input("Segure o dead man (botão 2) durante TODO o ensaio e tecle Enter...")
        ok, ls = p.comando(f"START,{amin},{amax},{per},{reps},0")
        if not ok:
            raise SystemExit(f"START recusado: {[l for l in ls if l.startswith('N,')]}")
    p.comando("ZERAR")
    t0 = time.time()
    print(f"Medindo por {a.duracao} s (cenário '{a.cenario}', carga {a.carga} us)...")
    eventos = []
    while time.time() - t0 < a.duracao:
        for l in p.linhas(1.0):
            if l.startswith("E,") and "EMERG" in l:
                eventos.append(l)
                print("  !!", l)
        rest = a.duracao - (time.time() - t0)
        print(f"\r  faltam {rest:5.0f} s", end="", flush=True)
    print()
    if a.rotina:
        p.comando("STOP")
    stats = ler_stats(p)      # STOP antes: o superloop recusa STATS com a rotina ativa
    p.comando("CARGA,0")
    p.comando("TELEM,1")
    data = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    linhas = []
    for s in stats:
        if isinstance(s, proto.Estatistica):
            for campo, valor in s.valores.items():
                linhas.append([data, exec_, nucleo, canal, a.cenario, a.carga,
                               0 if a.sem_telemetria else 1, a.duracao, s.nome, campo, valor])
    anexar_csv(ARQ_STATS, ["data", "exec", "nucleo_comunic", "canal", "cenario", "carga_us", "telemetria",
                           "duracao_s", "item", "campo", "valor"], linhas)
    imprimir_resumo(stats)
    if eventos:
        print(f"Atenção: {len(eventos)} emergência(s) durante o ensaio.")
    print(f"Gravado em {ARQ_STATS}")


def ensaio_rt3(a):
    p = Placa(a.porta)
    modo = p.info_modo()
    exec_ = modo.get("exec", "?")
    if exec_ == "rtos" and modo.get("nucleo_comunic") == "1":
        exec_ = "rtos_1nucleo"   # nas amostras de RT1/RT3 a versão vai no nome
    print(f"Versão na placa: {exec_}. RT3 = borda do dead man -> pinos de PWM em nível baixo.")
    print("Faça o ensaio com o motor livre (sem o braço). Ctrl+C interrompe.")
    p.comando(f"CARGA,{a.carga}")
    p.comando("ZERAR")
    p.comando("TELEM,1")       # o estado vem da telemetria
    amostras = []
    data = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        for i in range(a.n):
            if p.estado() == "EMERGENCIA":
                p.comando("RESET")
            input(f"[{i+1}/{a.n}] Segure o botão 2 e tecle Enter...")
            ok, ls = p.comando("START,15,40,60,5,0")
            if not ok:
                print("  START recusado:", [l for l in ls if l.startswith("N,")])
                continue
            print("  ...agora SOLTE o botão 2")
            ev = p.esperar_evento({"RT3_US"}, timeout=30)
            if ev is None:
                print("  sem RT3 (timeout)")
                p.comando("STOP")
                continue
            print(f"  RT3 = {ev.valor:.0f} us")
            amostras.append([data, exec_, proto.canal_da_porta(a.porta), a.cenario, a.carga, "RT3", i + 1, ev.valor])
            time.sleep(0.3)
            p.comando("RESET")
    except KeyboardInterrupt:
        print("\nInterrompido.")
    p.comando("CARGA,0")
    anexar_csv(ARQ_AMOSTRAS, ["data", "exec", "canal", "cenario", "carga_us", "requisito", "i", "lat_us"], amostras)
    stats = ler_stats(p)
    imprimir_resumo([s for s in stats if s and s.nome in ("RT3", "RT3T", "COM", "BT")])
    print(f"{len(amostras)} amostras gravadas em {ARQ_AMOSTRAS}")


def ensaio_rt1(a):
    p = Placa(a.porta)
    modo = p.info_modo()
    exec_ = modo.get("exec", "?")
    if exec_ == "rtos" and modo.get("nucleo_comunic") == "1":
        exec_ = "rtos_1nucleo"   # nas amostras de RT1/RT3 a versão vai no nome
    if modo.get("tara_ok") != "1":
        # A tara não fica gravada na ESP (some a cada reinício): o próprio script faz.
        if p.estado() in ("EXECUTANDO", "AGUARDANDO"):
            p.comando("STOP")
        if p.estado() == "EMERGENCIA":
            p.comando("RESET")
        input("Tara: NÃO encoste na célula de carga e tecle Enter...")
        ok, ls = p.comando("TARA")
        if not ok:
            raise SystemExit(f"TARA recusada: {[l for l in ls if l.startswith('N,')]}")
        ja = any(",TARA_OK" in l for l in ls)   # pode chegar junto com a resposta
        ev = True if ja else p.esperar_evento({"TARA_OK"}, timeout=10)
        if ev is None:
            raise SystemExit("A tara não terminou (célula de carga sem resposta?).")
        print("  tara feita.")
    print(f"Versão na placa: {exec_}. RT1 = borda do DOUT do HX711 -> primeira atuação do PID.")
    p.comando(f"CARGA,{a.carga}")
    p.comando("ZERAR")
    amostras = []
    data = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    p.comando("TELEM,1")       # o estado e a força vêm da telemetria
    limiar = "?"
    for l in p.comando("CFG")[1]:
        if "limiar_n=" in l:
            limiar = l.split("limiar_n=")[1].split(",")[0]
    print(f"Limiar do gatilho: {limiar} N (a força precisa passar disso, em módulo).")
    try:
        for i in range(a.n):
            st = p.estado()
            if st == "EMERGENCIA":
                p.comando("RESET")
            elif st in ("AGUARDANDO", "EXECUTANDO"):
                p.comando("STOP")
            input(f"[{i+1}/{a.n}] Mão FORA da célula, segure o botão 2 (sem soltar) e tecle Enter...")
            ok, ls = p.comando("START,15,40,60,5,1")
            if not ok:
                motivo = [l for l in ls if l.startswith("N,")]
                dica = "  (segure o botão 2 antes de teclar Enter)" if any("deadman" in l for l in motivo) else ""
                print("  START recusado:", motivo, dica)
                continue
            print("  ...continue segurando o botão 2 e aperte a célula de carga")
            fim = time.time() + 30
            f_max, res = 0.0, None
            while time.time() < fim and res is None:
                for l in p.linhas(0.1):
                    m = proto.interpretar(l)
                    if isinstance(m, proto.Telemetria):
                        f_max = max(f_max, abs(m.forca))
                    elif isinstance(m, proto.Evento):
                        if m.nome == "RT1_US":
                            res = ("ok", m.valor)
                        elif m.nome.startswith("EMERG") or m.nome in ("ROTINA_ABORT", "CELULA_FALHA"):
                            res = ("emerg", m.nome)
            if res is None:
                print(f"  sem gatilho em 30 s: força máxima lida {f_max:.1f} N (limiar {limiar} N)")
            elif res[0] == "emerg":
                print(f"  interrompido por {res[1]}" +
                      ("  (o botão 2 foi solto)" if res[1] == "EMERG_DEADMAN" else ""))
            else:
                print(f"  RT1 = {res[1]/1000:.2f} ms")
                amostras.append([data, exec_, proto.canal_da_porta(a.porta), a.cenario, a.carga, "RT1", i + 1, res[1]])
            time.sleep(0.3)
            if p.estado() == "EMERGENCIA":
                p.comando("RESET")
            else:
                p.comando("STOP")
            time.sleep(0.3)
    except KeyboardInterrupt:
        print("\nInterrompido.")
        p.comando("STOP")
    p.comando("CARGA,0")
    anexar_csv(ARQ_AMOSTRAS, ["data", "exec", "canal", "cenario", "carga_us", "requisito", "i", "lat_us"], amostras)
    stats = ler_stats(p)
    imprimir_resumo([s for s in stats if s and s.nome in ("RT1", "COM")])
    print(f"{len(amostras)} amostras gravadas em {ARQ_AMOSTRAS}")


def comparar(_a):
    if not os.path.exists(ARQ_STATS):
        raise SystemExit("Nenhum resultado ainda.")
    import pandas as pd
    d = pd.read_csv(ARQ_STATS, sep=";")
    d["versao"] = [(e if e != "rtos" else ("rtos" if str(n) == "0" else "rtos_1nucleo")) + f" [{c}]"
                   for e, n, c in zip(d["exec"], d["nucleo_comunic"], d["canal"])]
    # última medição de cada (versão, cenário)
    ult = d.groupby(["versao", "cenario"])["data"].transform("max")
    d = d[d["data"] == ult]
    for item, campos in (("ExecPID", ["per_med", "jit_max", "jit_p99", "exec_max", "resp_max", "dl_perdidos"]),
                         ("LerSens", ["jit_p99", "resp_max", "dl_perdidos"]),
                         ("Comunic", ["exec_med", "resp_max"]),
                         ("CPU", ["ocup_controle_pct", "ocup_comunic_pct"]),
                         ("BT", ["linhas_enviadas", "falhas_envio"])):
        sub = d[(d["item"] == item) & (d["campo"].isin(campos))]
        if sub.empty:
            continue
        print(f"\n== {item} ==")
        print(sub.pivot_table(index=["cenario", "versao"], columns="campo", values="valor")[campos]
              .to_string(float_format=lambda x: f"{x:.1f}"))
    if os.path.exists(ARQ_AMOSTRAS):
        a = pd.read_csv(ARQ_AMOSTRAS, sep=";")
        print("\n== Latências (us) ==")
        print(a.groupby(["requisito", "exec", "canal", "cenario"])["lat_us"]
              .agg(["count", "mean", "max", "min"]).to_string(float_format=lambda x: f"{x:.0f}"))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--porta", help="porta serial da ESP32 (ex.: COM5)")
    sub = ap.add_subparsers(dest="ensaio", required=True)
    t = sub.add_parser("temporal", help="RT2: período, jitter, deadlines, CPU")
    t.add_argument("--cenario", required=True, help="nome livre (baseline, telemetria, carga8ms...)")
    t.add_argument("--duracao", type=float, default=600)
    t.add_argument("--carga", type=int, default=0, help="us de espera ocupada na comunicação (0-15000)")
    t.add_argument("--sem-telemetria", action="store_true")
    t.add_argument("--rotina", help="ang_min,ang_max,periodo_s,reps (sem gatilho)")
    for nome, ajuda in (("rt3", "RT3: resposta do dead man"), ("rt1", "RT1: célula de carga -> PWM")):
        r = sub.add_parser(nome, help=ajuda)
        r.add_argument("--n", type=int, default=30)
        r.add_argument("--carga", type=int, default=0)
        r.add_argument("--cenario", default="padrao")
    sub.add_parser("comparar", help="tabela com os resultados gravados")
    a = ap.parse_args()
    if a.ensaio != "comparar" and not a.porta:
        sys.exit("Informe --porta")
    {"temporal": ensaio_temporal, "rt3": ensaio_rt3, "rt1": ensaio_rt1, "comparar": comparar}[a.ensaio](a)
