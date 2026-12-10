# Guia de uso: exoesqueleto de cotovelo (SEM0544), versão com Bluetooth

Este guia explica como o sistema funciona e como compilar, gravar, escolher a versão do programa, calibrar, operar e medir os requisitos temporais.

---

## 1. Como o sistema funciona

O exoesqueleto move o cotovelo do paciente numa trajetória senoidal de flexão e extensão. O fluxo é este:

1. O fisioterapeuta escolhe a rotina no PC (ângulos, período, repetições) e clica em **INICIAR**.
2. O sistema fica em **AGUARDANDO** até o paciente fazer força na **célula de carga**. Com o gatilho desligado, começa na hora.
3. A ESP32 gera a referência senoidal e um **PID** controla o motor (ponte H) com base no **potenciômetro** do servo.
4. Durante todo o movimento, alguém precisa **segurar o botão 2 (dead man)**. Soltar o botão, apertar o **botão 1 (emergência)** ou passar dos limites de ângulo corta o motor na hora.

```
 PC (interface)  <── USB ou Bluetooth ──>  ESP32  ──PWM──> Ponte H BTS7960 ──> Motor DC (servo sem placa)
                                    ^  ^                                      |
                     HX711 ─────────┘  └──── ADC ──── potenciômetro do servo <┘
                     (célula de carga)       botões 1 e 2 (GPIO + interrupção)
```

**Estados:**

```
PARADO --START--> AGUARDANDO --(força > limiar ou START sem gatilho)--> EXECUTANDO
EXECUTANDO --(fim da rotina ou STOP)--> PARADO
qualquer estado --(dead man solto / botão 1 / limite / falha)--> EMERGENCIA --RESET--> PARADO
```

**Convenção de ângulo:** 0° = braço estendido; o ângulo cresce com a flexão (90° = flexionado). As rotinas aceitam de 15° a 85°.

---

## 2. As versões do programa

O firmware existe em três versões. As **funcionalidades são as mesmas** (`src/sistema.cpp`); muda só a forma de executá-las:

| Nome no PlatformIO | Tipo | Como executa | Para que serve |
|---|---|---|---|
| `rtos` (**padrão**) | **concorrente e paralela** | 6 tarefas FreeRTOS com prioridades. Controle no **núcleo 1** e comunicação no **núcleo 0** | versão final do projeto |
| `rtos_1nucleo` | concorrente, sem paralelismo | as mesmas 6 tarefas, todas no núcleo 1 | mostrar que as **prioridades** sozinhas já protegem o controle |
| `superloop` | **sequencial** | um laço único chama as funções em série, cada uma quando chega a sua hora | referência para a comparação exigida no roteiro |

> "Sequencial" e "superloop" são a mesma coisa neste projeto: o superloop é a versão sequencial.

Arquivos de cada versão:
- `src/exec_rtos.cpp`: criação das tarefas, prioridades, núcleos (usado por `rtos` e `rtos_1nucleo`);
- `src/exec_superloop.cpp`: o laço único (usado por `superloop`).

Detalhes técnicos (tabela de tarefas, mecanismos de sincronização, limitações): `docs/ARQUITETURA_SOFTWARE.md`.

---

## 3. Pré-requisitos

| Item | Observação |
|---|---|
| VS Code + extensão **PlatformIO IDE** | a primeira compilação baixa a plataforma `espressif32@6.9.0` (core Arduino 2.0.17). Precisa de internet só na primeira vez |
| Driver USB da placa | **CP210x** ou **CH340**, conforme o chip da sua ESP32. Sem ele a porta COM não aparece |
| Cabo USB **de dados** | alguns cabos só carregam |
| Python 3.10+ (para a interface e os ensaios) | `pip install -r interface/requirements.txt` |
| Bluetooth no PC (opcional) | notebook com Bluetooth ou um adaptador USB. Celular Android também serve (iPhone não tem Bluetooth serial) |

---

## 4. Compilar e gravar

### 4.1 Pelo VS Code
1. **File → Open Folder** e abra `Trabalho-de-Exoesqueleto` (a pasta que tem o `platformio.ini`).
2. **Escolha a versão:** na barra azul inferior, clique em `Default (Trabalho-de-Exoesqueleto)` ou `env:...` e selecione `env:rtos`, `env:rtos_1nucleo` ou `env:superloop`.
3. **Compilar:** ícone ✓ (Build) na barra inferior.
4. **Gravar:** ícone → (Upload), com a ESP32 conectada.
5. **Ver a saída:** ícone de tomada (Serial Monitor), a 115200 baud.

Antes de gravar, **feche o Monitor Serial e a interface Python**: a porta COM só abre em um programa por vez.

### 4.2 Pelo terminal (dentro da pasta do projeto)
```
pio run -e rtos                      # só compila
pio run -e rtos -t upload            # compila e grava
pio run -e superloop -t upload       # grava a versão sequencial
pio run -e rtos_1nucleo -t upload    # grava a concorrente em um núcleo
pio device monitor                   # monitor serial
```

### 4.3 Conferir qual versão está gravada
Logo depois do reset aparece:
```
I,BOOT,versao=3.0,exec=rtos,nucleo_comunic=0,sim=0,deadman=1,celula=1
```
- `exec=rtos` + `nucleo_comunic=0` → paralela (`rtos`);
- `exec=rtos` + `nucleo_comunic=1` → `rtos_1nucleo`;
- `exec=superloop` → sequencial.

O comando `CFG` mostra a mesma informação a qualquer momento (linha `I,MODO`).

### 4.4 Se a gravação falhar
| Sintoma | Solução |
|---|---|
| `Failed to connect ... Wrong boot mode` / `Timed out waiting for packet header` | segure o botão **BOOT** da placa quando aparecer `Connecting....` e solte quando começar a gravar |
| `could not open port` / `Access denied` | feche o Monitor Serial, a interface e o `ensaio.py` |
| a porta COM não aparece | instale o driver CP210x/CH340 ou troque o cabo |
| a placa não liga depois de gravar, ou reinicia sem parar | o GPIO 12 (SCK do HX711) é pino de *strapping*: nada pode puxá-lo para nível alto no boot. Desconecte o HX711, grave e teste |
| erro de `ledcSetup` não declarado | a plataforma não é a 6.9.0. Não altere a linha `platform` do `platformio.ini` |

---

## 5. Comunicação por Bluetooth

O cabo USB continua funcionando sempre. O Bluetooth é um **segundo canal**, ao mesmo tempo, com o mesmo protocolo. A gravação do firmware continua sendo pelo cabo.

### 5.1 Parear (uma vez por PC)
1. Grave o firmware e ligue a ESP32. A linha `I,BOOT,...,bt=1,bt_nome=Exoesqueleto-SEM0544` confirma o Bluetooth ligado.
2. No Windows: **Configurações → Bluetooth e dispositivos → Adicionar dispositivo → Bluetooth** e escolha **Exoesqueleto-SEM0544**. Se pedir PIN, use `1234` ou `0000`.
3. O Windows cria **duas portas COM** para o aparelho. Só a de **saída** serve. As interfaces mostram essas portas como `COMx - Bluetooth` e `COMx - Bluetooth (entrada - não use)`.
   - Para conferir à mão: Painel de Controle → Dispositivos e Impressoras → Exoesqueleto-SEM0544 → Propriedades → Serviços (ou "Mais opções de Bluetooth" → aba "Portas COM").

### 5.2 Usar
- **Interface:** escolha a porta `COMx - Bluetooth` e clique **Conectar**. A conexão pode levar alguns segundos e gera o evento `BT_CONECTADO` no log.
- **Pong e ensaios:** igual, com a porta do Bluetooth (`--porta COM8`, por exemplo).
- **Celular Android:** um app de terminal Bluetooth (ex.: "Serial Bluetooth Terminal") conecta direto e aceita os comandos do protocolo (`PING`, `STOP`, `STATS`...).

### 5.3 Cabo e Bluetooth juntos
- Dá para ter a interface no cabo e outro programa no Bluetooth (ou o contrário). Todos recebem a mesma telemetria e qualquer um pode mandar comandos.
- A **porta COM do cabo** só abre em um programa por vez; a do Bluetooth também. São portas diferentes, então um programa em cada funciona.

### 5.4 Se não conectar
| Sintoma | Solução |
|---|---|
| `could not open port` / o tempo esgota | ESP32 ligada? Porta de **saída** (não a de entrada)? Tente desparear e parear de novo |
| conecta, mas não chega nada | outro programa já está conectado pelo Bluetooth (só um cliente por vez). Feche-o |
| telemetria falhando com o PC longe | sinal fraco: aproxime o PC. O `STATS` mostra as `falhas_envio` na linha `S,BT` |
| aparece `I,BT,falha_ao_iniciar` | falta de memória ou firmware gravado sem a tabela `huge_app`. Grave de novo pelo PlatformIO |

**Segurança:** perder o Bluetooth **não** desliga nada nem para a rotina, porque o dead man e o botão de emergência são físicos. Mas, sem conexão, o fisioterapeuta perde a supervisão: na dúvida, pare com o botão 1.

**Superloop + Bluetooth:** com sinal ruim, o envio pode travar o laço inteiro por até 1 s, inclusive o dead man. Use essa combinação só em ensaio, **sem o braço**.

---

## 5b. Opções do firmware (`include/config.h`)

| Opção | Valor | Efeito |
|---|---|---|
| `MODO_SIMULACAO` | `0` (padrão) | hardware real |
| | `1` | planta simulada dentro da ESP32: testa tudo só com a placa, sem motor, pot ou HX711. Habilita os comandos `FORCA,N` e `SIMPOS,graus` |
| `USAR_DEADMAN` | `1` (padrão) | exige o botão 2 pressionado para mover |
| | `0` | ignora o dead man. **Nunca use com o exoesqueleto no braço** |
| `USAR_CELULA` | `1` (padrão) | usa a célula de carga e o gatilho por força |
| | `0` | célula desligada; só funciona `START` com gatilho = 0 |
| `USAR_BLUETOOTH` | `1` (padrão nesta versão) | cabo USB + Bluetooth |
| | `0` | só cabo USB |
| `NOME_BLUETOOTH` | `"Exoesqueleto-SEM0544"` | nome que aparece ao parear |

Também dá para trocar essas opções sem editar o `config.h`. No `platformio.ini`, descomente a linha desejada em `build_flags` (por exemplo `-DMODO_SIMULACAO=1`); ela vale para as três versões.

Pinos, períodos, limites de ângulo e velocidades também ficam no `config.h`.

---

## 6. Primeira sessão no hardware (calibração)

Faça na ordem, **sem o braço** e com ganhos baixos. Use a interface (seção 7) ou digite os comandos no Monitor Serial. Ao final, **`SALVAR`** grava tudo na flash da ESP32, e os valores continuam valendo depois de desligar ou regravar.

### 6.1 Potenciômetro (ângulo)
1. Sistema **parado**. Deixe o **braço reto (0°)**, conferindo com o goniômetro, e clique **Cal. 0° (reto)** (`CALMIN`).
2. Coloque a junta em **90°** e clique **Cal. 90°** (`CALMAX`).
3. Clique **Salvar na ESP** (`SALVAR`).
4. Confira: movendo a junta à mão, o ângulo da barra superior deve bater com o goniômetro.

> Montagem de 03/12: o zero do potenciômetro foi ajustado. Com o braço reto a leitura fica em ~4000 de 4095 (não satura mais), por isso a calibração agora é em 0°. **A calibração é obrigatória**: os valores padrão do firmware são uma estimativa conservadora (superestimam o ângulo, então os limites disparam cedo). A calibração antiga, feita em 12°, é ignorada automaticamente.

### 6.2 Sentido do motor
1. Faça uma rotina curta sem gatilho (preset "Teste de sentido").
2. O ângulo tem que **acompanhar** a referência. Se o motor for para o lado contrário (o ângulo foge e aparece `EMERG_SEGUIMENTO` ou `EMERG_HOMING`), use `INVERTER,1` (ou `INVERTER,0`) e `SALVAR`.

### 6.3 Célula de carga
1. Célula sem carga: **Tara** (`TARA`). Espere `TARA_OK` (~1 s).
2. Apoie um peso conhecido, digite o valor em newtons em **Peso conhecido (N)** (1 kg = 9,81 N) e clique **Cal.** (`CALFORCA,9.81`). Espere `CALFORCA_OK`.
3. Tire o peso: a força deve voltar a ~0 N.
4. `SALVAR` grava a escala. **A tara não é salva:** faça `TARA` no início de cada sessão.

### 6.4 Ganhos do PID
- Padrão do hardware: Kp = 10, Ki = Kd = 0, PWM máximo 250 (`LIMPWM`).
- Ordem de sintonia: aumente **ZM** (zona morta) até o motor vencer o atrito (~150 no ensaio de 28/11), depois Kp, depois Ki, por último Kd.
- Use amplitude pequena e período longo.
- Botão **Enviar ganhos**, e `SALVAR` quando estiver bom.

---

## 7. Interface gráfica

```
cd interface
pip install -r requirements.txt
python interface_exo.py           # com a ESP32
python interface_exo.py --demo    # sem ESP32, para conhecer a tela
```
1. Escolha a porta COM e clique **Conectar**.
2. **Rotina:** escolha um preset ou "Personalizada". A interface mostra a velocidade e fica vermelha se passar do limite. Marque "Esperar força na célula de carga" para usar o gatilho.
3. **▶ INICIAR ROTINA / ■ PARAR / Reset da emergência.**
4. **Gravar CSV:** grava a telemetria em um arquivo e os eventos e estatísticas em `<nome>_eventos.csv`.
5. **Comando manual:** qualquer comando do protocolo (`docs/PROTOCOLO.md`).

### Operação segura (checklist)
- [ ] **Ordem de ligar:** ESP (USB) → interface conectada → **só então** a fonte do motor. Para desligar: fonte do motor primeiro. Nunca grave o firmware com a fonte do motor ligada.
- [ ] Calibração feita e salva; `TARA` feita na sessão.
- [ ] Primeiro teste de cada dia **sem o braço**.
- [ ] Alguém segurando o **botão 2** durante toda a rotina, com o **botão 1** ao alcance.
- [ ] Depois de uma emergência: entender a causa pelo log antes de clicar em **Reset**.

### O que significam as recusas do START (`N,START,...`)
| Motivo | O que fazer |
|---|---|
| `angulos_fora_do_limite` | usar 5 ≤ mín < máx ≤ 85 |
| `rotina_rapida_demais` | aumentar o período: π·(máx − mín)/período deve ser ≤ o limite (4 °/s por padrão). Para apresentação, dá para subir o limite na caixa **Vel. máx. (°/s)** (até 30; volta a 4 quando a ESP reinicia) |
| `deadman_solto` | segurar o botão 2 |
| `faca_TARA_antes` / `calibre_a_escala_CALFORCA_ou_ESCALA` | seção 6.3 |
| `celula_sem_resposta` | conferir as ligações do HX711 (VCC, GND, DT 13, SCK 12) |
| `forca_ja_acima_do_limiar` | tirar a mão da célula, refazer a `TARA` ou aumentar o `LIMIAR` |
| `junta_fora_da_faixa_de_operacao` | a junta está acima de 90°: abaixe-a |
| `leitura_do_pot_no_minimo_reengrenar_e_recalibrar` | a leitura do pot chegou ao mínimo do ADC (≤ 170 mV): a engrenagem/pot saiu de posição. Reengrene com o braço reto lendo ~3000 mV e recalibre |
| `junta_hiperestendida` | a junta está abaixo de −3°: traga o braço para a posição reta ou um pouco flexionada |
| `estado` | o sistema não está em PARADO (use PARAR ou Reset) |

### Emergências
| Evento | Causa |
|---|---|
| `EMERG_DEADMAN` | botão 2 solto |
| `EMERG_BOTAO` | botão 1 apertado |
| `EMERG_LIMITE` | ângulo acima de 90° ou abaixo de −3° (hiperextensão), em qualquer fase da rotina. Se acontecer logo no início, confira o sentido do motor (`INVERTER`) |
| `EMERG_SENSOR` | salto brusco na leitura do potenciômetro (mau contato) |
| `EMERG_SEGUIMENTO` | erro maior que 15° por mais de 1 s (sentido invertido, ganho baixo, travamento) |
| `EMERG_HOMING` | não saiu da zona cega em 5 s (sentido invertido ou `HOMEPWM` baixo) |

---

## 8. Medir os requisitos temporais e comparar as versões

Tudo é medido pela própria ESP32 (`esp_timer` + interrupções), sem osciloscópio.

| Requisito | Limite |
|---|---|
| RT1: célula de carga (dado pronto do HX711) até a primeira atuação do PID | ≤ 60 ms |
| RT2: PID com T = 10 ms, jitter p99 ≤ 1 ms, 0 deadlines perdidos (D = 5 ms) em 10 min | — |
| RT3: borda do botão até o PWM cortado | ≤ 5 ms |

### Manualmente (interface ou Monitor Serial)
1. `ZERAR`.
2. Faça o que quiser medir (deixe rodando, faça rotinas, solte o dead man...).
3. `STATS`. Na versão superloop, pare a rotina antes.

### Automaticamente (`interface/ensaio.py`)
Feche a interface e o Monitor Serial. Para **cada versão** (grave `rtos`, depois `rtos_1nucleo`, depois `superloop`):
```
cd interface
python ensaio.py --porta COM5 temporal --cenario baseline --sem-telemetria --duracao 600
python ensaio.py --porta COM5 temporal --cenario telemetria --duracao 600
python ensaio.py --porta COM5 temporal --cenario carga8ms --carga 8000 --duracao 600
python ensaio.py --porta COM5 rt3 --n 30
python ensaio.py --porta COM5 rt3 --n 30 --carga 8000 --cenario carga8ms
python ensaio.py --porta COM5 rt1 --n 20
```
No fim:
```
python ensaio.py comparar
```
Isso imprime a tabela sequencial × concorrente × paralela.

- Os dados ficam em `interface/resultados/estatisticas.csv` e `interface/resultados/amostras_rt.csv`.
- `--duracao 600` = os 10 min do RT2. Para testar o procedimento, use `--duracao 60`.
- `--carga 8000` simula 8 ms de processamento extra na comunicação a cada 20 ms ("comportamento sob carga").
- Os ensaios de RT3 movem o motor: faça-os **sem o braço**.

**O que esperar:** na versão paralela, o PID não deve perder deadlines nem com carga. No superloop, com carga, o jitter e o tempo de resposta chegam a vários ms e o RT3 cresce, porque o dead man só é verificado uma vez por volta do laço. Explicação completa em `docs/ARQUITETURA_SOFTWARE.md`, seção 5.

---

## 9. Testar sem o hardware

- **Só com a ESP32:** `MODO_SIMULACAO 1` no `config.h` e `USAR_DEADMAN 0` (ou o jumper do GPIO 18 ao GPIO 5). Grave qualquer versão. Na interface use **Aplicar força** para disparar o gatilho e **Forçar 130°** para testar o limite.
- **Sem nada:** `python interface_exo.py --demo` ou `python ../pong/pong_exo.py --demo`.

---

## 10. Mapa dos arquivos

```
platformio.ini              versões (env:rtos, env:rtos_1nucleo, env:superloop)
include/config.h            pinos, períodos, limites, opções
include/sistema.h           interface entre as funcionalidades e os executivos
include/estatisticas.h      medição de período, jitter, execução, resposta, deadlines
include/hx711_simples.h     leitura do HX711
src/sistema.cpp             TODAS as funcionalidades (comuns às versões)
src/exec_rtos.cpp           versão concorrente/paralela (FreeRTOS)
src/exec_superloop.cpp      versão sequencial (superloop)
interface/interface_exo.py  interface gráfica
interface/ensaio.py         ensaios temporais e comparação
interface/protocolo.py      parser do protocolo + detecção de portas (cabo / Bluetooth)
pong/pong_exo.py            Simple Pong (cabo ou Bluetooth; CPU ou fisioterapeuta no celular)
pong/servidor_celular.py    página do celular para o fisioterapeuta
docs/ARQUITETURA_SOFTWARE.md  tarefas, sincronização, requisitos, método de medição
docs/PROTOCOLO.md           todos os comandos e mensagens
docs/TESTES_BANCADA.md      ligações e roteiro de testes funcionais
```
