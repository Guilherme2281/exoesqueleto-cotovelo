"""Servidor web local para o fisioterapeuta jogar pelo celular.

O PC (que já está ligado à ESP32 pela USB) serve uma página na rede local.
O celular, na mesma rede Wi-Fi, abre http://<IP do PC>:8080 e:
  - recebe o estado do jogo (bola, raquetes, placar, tempo) ~30 vezes por segundo;
  - envia a posição da raquete da esquerda (dedo na tela).

Cada quadro do celular é um único POST /jogo com {"y": 0..1}; a resposta
traz o estado do jogo. Só biblioteca padrão do Python (sem instalar nada).

Segurança: o servidor só recebe a posição de uma raquete. Ele não tem acesso
à ESP32 e não envia nenhum comando ao exoesqueleto.
"""
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGINA = r"""<!DOCTYPE html>
<html lang="pt-BR"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no">
<title>Pong - Fisioterapeuta</title>
<style>
  html, body { margin: 0; height: 100%; background: #0f172a; color: #e2e8f0;
               font-family: system-ui, sans-serif; overflow: hidden; touch-action: none; }
  #topo { position: fixed; top: 0; left: 0; right: 0; text-align: center; padding: 6px;
          font-size: 15px; background: rgba(15,23,42,.85); }
  #topo button { font-size: 16px; width: 34px; border-radius: 6px; border: 0; }
  canvas { display: block; margin: 0 auto; }
  #aviso { position: fixed; inset: 0; display: none; align-items: center; justify-content: center;
           text-align: center; font-size: 20px; padding: 24px; background: #0f172a; }
  @media (orientation: portrait) { #aviso { display: flex; } }
</style></head>
<body>
<div id="topo">Arraste o dedo para mover a raquete <b>da esquerda</b> · <span id="st">conectando...</span>
  · sensibilidade <button id="menos">−</button> <b id="sens"></b> <button id="mais">+</button></div>
<canvas id="c"></canvas>
<div id="aviso">Gire o celular para a horizontal 🔄</div>
<script>
const LARG = 800, ALT = 480, RAQ = 90/480, BOLA = 12;
const cv = document.getElementById('c'), cx = cv.getContext('2d');
const st = document.getElementById('st');
let escala = 1, meuY = 0.5, estado = null, erros = 0;
// Arraste RELATIVO: tocar não faz a raquete pular; ela anda o quanto o dedo andar,
// multiplicado pela sensibilidade (1 = a altura da tela inteira percorre o campo todo).
let sens = parseFloat(localStorage.getItem('sens') || '0.6');
let dedo0 = null, raq0 = 0.5;
function mostrarSens() { document.getElementById('sens').textContent = sens.toFixed(1); }
function mudarSens(d) {
  sens = Math.min(2, Math.max(0.2, Math.round((sens + d) * 10) / 10));
  try { localStorage.setItem('sens', sens); } catch (_) {}
  mostrarSens();
}
document.getElementById('menos').onclick = () => mudarSens(-0.1);
document.getElementById('mais').onclick = () => mudarSens(+0.1);
mostrarSens();

function ajustar() {
  escala = Math.min(innerWidth / LARG, (innerHeight - 34) / ALT);
  cv.width = LARG * escala; cv.height = ALT * escala; cv.style.marginTop = '34px';
}
addEventListener('resize', ajustar); ajustar();

function posDedo(e) {
  const t = e.touches ? e.touches[0] : e;
  const r = cv.getBoundingClientRect();
  return (t.clientY - r.top) / r.height;
}
function inicio(e) { e.preventDefault(); dedo0 = posDedo(e); raq0 = meuY; }
function move(e) {
  e.preventDefault();
  if (dedo0 === null) return;
  meuY = Math.min(1, Math.max(0, raq0 + (posDedo(e) - dedo0) * sens));
}
function fim() { dedo0 = null; }
cv.addEventListener('touchstart', inicio, {passive: false});
cv.addEventListener('touchmove', move, {passive: false});
cv.addEventListener('touchend', fim);
cv.addEventListener('mousedown', inicio);
cv.addEventListener('mousemove', move);
addEventListener('mouseup', fim);

function desenhar() {
  const s = estado, e = escala;
  cx.fillStyle = '#0f172a'; cx.fillRect(0, 0, cv.width, cv.height);
  cx.strokeStyle = '#334155'; cx.lineWidth = 3 * e; cx.setLineDash([12 * e, 12 * e]);
  cx.beginPath(); cx.moveTo(cv.width / 2, 0); cx.lineTo(cv.width / 2, cv.height); cx.stroke();
  cx.setLineDash([]);
  if (!s) return;
  const raq = (x, y, cor) => { cx.fillStyle = cor;
    cx.fillRect(x * e, (y - RAQ / 2) * ALT * e, 12 * e, RAQ * ALT * e); };
  // fisioterapeuta: posição real no jogo (cheia) e para onde o dedo está levando (contorno)
  const yf = (s.y_fisio !== undefined) ? s.y_fisio : meuY;
  raq(18, yf, '#f59e0b');
  cx.strokeStyle = '#f59e0b'; cx.lineWidth = 1.5 * e;
  cx.strokeRect(18 * e, (meuY - RAQ / 2) * ALT * e, 12 * e, RAQ * ALT * e);
  raq(LARG - 30, s.y_pac, '#22c55e');       // paciente
  cx.fillStyle = 'white';
  cx.fillRect((s.bx * LARG - BOLA / 2) * e, (s.by * ALT - BOLA / 2) * e, BOLA * e, BOLA * e);
  cx.font = `bold ${22 * e}px monospace`; cx.textAlign = 'center';
  cx.fillText(`${s.p_fisio}   ${s.p_pac}`, cv.width / 2, 34 * e);
  cx.font = `${12 * e}px monospace`; cx.fillStyle = '#94a3b8';
  cx.fillText(`Fisio  x  ${s.nome || 'Paciente'}   |   ${Math.ceil(s.resta)} s   |   rebatidas do paciente: ${s.rebatidas}`,
              cv.width / 2, cv.height - 10 * e);
  if (s.msg) { cx.fillStyle = '#fbbf24'; cx.font = `bold ${16 * e}px sans-serif`;
               s.msg.split('\n').forEach((l, i) => cx.fillText(l, cv.width / 2, cv.height / 2 - 40 * e + i * 22 * e)); }
}

async function laco() {
  try {
    const r = await fetch('/jogo', {method: 'POST', body: JSON.stringify({y: meuY})});
    estado = await r.json(); erros = 0;
    st.textContent = estado.pausado ? 'aguardando o início no PC' : 'jogando';
  } catch (_) {
    if (++erros > 5) st.textContent = 'sem conexão com o PC';
  }
  desenhar();
  setTimeout(laco, 30);
}
laco();
</script></body></html>
"""


def ip_local():
    """IP do PC na rede local (não envia nenhum pacote)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class ServidorCelular:
    def __init__(self, porta=8080):
        self.porta = porta
        self.y_celular = 0.5          # posição da raquete enviada pelo celular (0 = topo)
        self.t_ultimo = 0.0           # último contato do celular
        self.estado = {}              # publicado pelo jogo a cada quadro
        self._srv = None

    @property
    def conectado(self):
        return time.time() - self.t_ultimo < 1.0

    @property
    def url(self):
        return f"http://{ip_local()}:{self.porta}"

    def iniciar(self):
        dono = self

        class Tratador(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _responder(self, codigo, tipo, corpo):
                self.send_response(codigo)
                self.send_header("Content-Type", tipo)
                self.send_header("Content-Length", str(len(corpo)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(corpo)

            def do_GET(self):
                if self.path in ("/", "/index.html"):
                    self._responder(200, "text/html; charset=utf-8", PAGINA.encode())
                else:
                    self._responder(404, "text/plain", b"nao encontrado")

            def do_POST(self):
                if self.path != "/jogo":
                    self._responder(404, "text/plain", b"nao encontrado")
                    return
                n = min(int(self.headers.get("Content-Length", 0)), 256)
                try:
                    y = float(json.loads(self.rfile.read(n) or b"{}").get("y", 0.5))
                    if 0.0 <= y <= 1.0:
                        dono.y_celular = y
                        dono.t_ultimo = time.time()
                except (ValueError, TypeError, AttributeError):
                    pass
                self._responder(200, "application/json", json.dumps(dono.estado).encode())

        self._srv = ThreadingHTTPServer(("0.0.0.0", self.porta), Tratador)
        self._srv.daemon_threads = True
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()

    def parar(self):
        if self._srv:
            self._srv.shutdown()
            self._srv.server_close()
            self._srv = None
