# Junta robótica de cotovelo para fisioterapia (SEM0544)

Projeto final da disciplina **SEM0544 – Sistemas Embarcados** (EESC-USP, 2026). Uma junta de cotovelo com um grau de liberdade executa rotinas de flexão e extensão iniciadas pela força do paciente. O mesmo firmware para ESP32 é compilado em três versões, uma sequencial e duas concorrentes com FreeRTOS, para comparar experimentalmente o efeito do escalonamento nos requisitos de tempo real.

<p align="center">
  <img src="docs/img/cad_externa.png" height="260" alt="Modelo CAD da junta">
  <img src="docs/img/montagem_celula.jpg" height="260" alt="Junta montada com a célula de carga">
</p>

## Sumário

- [Visão geral](#visão-geral)
- [Estrutura do repositório](#estrutura-do-repositório)
- [Hardware](#hardware)
- [Firmware: compilar e gravar](#firmware-compilar-e-gravar)
- [Programas no computador](#programas-no-computador)
- [Operação básica](#operação-básica)
- [Ensaios temporais](#ensaios-temporais)
- [Projeto mecânico (CAD)](#projeto-mecânico-cad)
- [Documentação](#documentação)
- [Equipe](#equipe)

## Visão geral

- **Atuador:** servo DS3240 (40 kg·cm) sem a placa interna, acionado por uma ponte H BTS7960, com redução de 2:1 por engrenagens.
- **Sensores:** potenciômetro do próprio servo (ângulo) e célula de carga de 5 kg com HX711 (força do paciente, usada como gatilho).
- **Segurança:** botão *dead man* e botão de emergência, que cortam o PWM na própria interrupção (versões RTOS).
- **Controle:** PID de posição a 10 ms, referência cossenoidal entre dois ângulos.
- **Supervisão:** USB (UART a 115 200 baud) e Bluetooth SPP ao mesmo tempo, com o mesmo pacote de mensagem.

| Ambiente (`platformio.ini`) | Versão | Execução |
|---|---|---|
| `rtos` (padrão) | concorrente e paralela | 6 tarefas FreeRTOS; comunicação no núcleo 0, controle no núcleo 1 |
| `rtos_1nucleo` | concorrente | as mesmas tarefas, todas no núcleo 1 |
| `superloop` | sequencial | laço único com agenda por tempo |

As funcionalidades ficam em `src/sistema.cpp` e são idênticas nas três versões; só muda o executivo (`src/exec_rtos.cpp` ou `src/exec_superloop.cpp`).

> **Atenção:** a versão `superloop` serve como referência de comparação. Não a utilize com Bluetooth em uma pessoa, pois um envio bloqueado pelo rádio para o laço inteiro, inclusive a leitura dos botões de segurança.

## Estrutura do repositório

```
.
├── platformio.ini          ambientes rtos, rtos_1nucleo e superloop
├── include/                config.h (pinos, períodos, ganhos, limites), sistema.h, estatisticas.h, hx711_simples.h
├── src/                    sistema.cpp (funcionalidades), exec_rtos.cpp, exec_superloop.cpp
├── interface/              interface gráfica, script de ensaios e protocolo (Python)
│   └── resultados/         estatísticas e amostras dos ensaios usados no relatório
├── pong/                   jogo Pong controlado pela junta (computador e celular)
├── Ensaios/                registros de bancada (telemetria de rotinas)
├── cad/                    projeto mecânico no Autodesk Inventor
└── docs/                   guias, protocolo, arquitetura e imagens
```

## Hardware

| Componente | Ligação na ESP32 |
|---|---|
| Ponte H BTS7960 (RPWM / LPWM) | PWM do LEDC, 20 kHz, 10 bits |
| Potenciômetro do servo | entrada do ADC1 (o ADC2 não funciona com o Bluetooth ligado) |
| HX711 (DOUT / SCK) | GPIO digitais; o SCK usa o GPIO 12, que não pode estar em nível alto no boot |
| Botões *dead man* e emergência | entradas com *pull-down* interno e interrupção |

A pinagem exata está em `include/config.h` e o diagrama elétrico completo em [`docs/img/diagrama_eletrico.png`](docs/img/diagrama_eletrico.png). A alimentação vem de uma fonte de 12 V com dois reguladores *buck*, um para o motor e outro para a lógica.

> Como as entradas R_EN e L_EN da ponte H estão fixas em 5 V, **ligue a ESP32 antes da alimentação do motor**.

## Firmware: compilar e gravar

Requisitos: [VS Code](https://code.visualstudio.com/) com a extensão **PlatformIO IDE** e o *driver* USB-serial da placa (CP210x, CH340 ou CH9102, conforme o modelo).

1. Abra esta pasta no VS Code (*File → Open Folder*).
2. Na primeira abertura, o PlatformIO baixa a plataforma `espressif32@6.9.0` (core Arduino-ESP32 2.0.17). Essa versão está fixada de propósito: o core 3.x removeu `ledcSetup`/`ledcAttachPin`.
3. Escolha o ambiente na barra inferior (`env:rtos`, `env:rtos_1nucleo` ou `env:superloop`).
4. Clique em *Upload*.

Pela linha de comando:

```bash
pio run -e rtos -t upload        # versão final, concorrente e paralela
pio run -e superloop -t upload   # versão sequencial
pio device monitor -b 115200     # monitor serial
```

Para compilar sem Bluetooth, acrescente `-DUSAR_BLUETOOTH=0` aos `build_flags` do ambiente. Se a gravação falhar com *Wrong boot mode*, segure o botão BOOT da placa quando aparecer `Connecting....`.

## Programas no computador

Requisitos: Python 3 (com Tkinter, incluído no instalador oficial do Windows).

```bash
pip install -r interface/requirements.txt
```

| Programa | Uso |
|---|---|
| `interface/interface_exo.py` | interface gráfica: conexão, gráficos de ângulo, referência, força e PWM, rotinas, calibração e ganhos. `--demo` funciona sem a placa |
| `interface/ensaio.py` | ensaios temporais automáticos (RT1, RT2, RT3 e carga) e tabela comparativa |
| `pong/pong_exo.py` | Pong controlado pela força ou pelo ângulo, contra a CPU ou contra o fisioterapeuta no celular |

A porta serial só pode ser usada por um programa de cada vez: feche o monitor do PlatformIO antes de abrir a interface ou o script de ensaios.

**Bluetooth:** pareie o aparelho `Exoesqueleto-SEM0544` no Windows (PIN 1234 ou 0000, se pedido) e use a porta COM de saída criada pelo pareamento, da mesma forma que a porta do cabo. Detalhes em `docs/GUIA_DE_USO.md`, seção 5.

## Operação básica

1. Ligue a ESP32 e, em seguida, a alimentação do motor.
2. Abra a interface, conecte à porta COM e calibre o ângulo (0° com o braço reto e 90°) e a força (tara e peso conhecido). Use **SALVAR** para gravar a calibração na memória da placa.
3. Defina os ângulos mínimo e máximo (5° a 85°), o período e o número de repetições.
4. Com o *dead man* pressionado, envie a rotina. O sistema aguarda até a força passar de 5 N e então executa os ciclos.
5. Soltar o *dead man* ou apertar a emergência corta o PWM imediatamente. Use **RESET** para voltar ao estado parado.

Os comandos aceitos pelo firmware (`START`, `STOP`, `RESET`, `PID`, `TARA`, `CALFORCA`, `SALVAR`, `CARGA`, `STATS`) estão descritos em `docs/PROTOCOLO.md` e podem ser enviados por qualquer terminal serial.

## Ensaios temporais

```bash
cd interface
python ensaio.py --help          # opções de cada ensaio
python ensaio.py comparar        # tabela comparativa das medições salvas
```

Cada ensaio grava os resultados em `interface/resultados/` (`estatisticas.csv` e `amostras_rt.csv`). Os arquivos deste repositório são os utilizados no relatório técnico do projeto. O procedimento completo está em `docs/TESTES_BANCADA.md`.

| Requisito | Definição | Limite |
|---|---|---|
| RT1 | borda do HX711 → primeira atuação do PID | ≤ 60 ms |
| RT2 | *jitter* p99 do PID / tempo de resposta | ≤ 1 ms / ≤ 5 ms |
| RT3 | borda do *dead man* → PWM em nível baixo | ≤ 5 ms |

## Projeto mecânico (CAD)

<p align="center">
  <img src="docs/img/cad_externa.png" height="300" alt="Perspectiva externa, com cotas em milímetros">
  <img src="docs/img/cad_interna.png" height="300" alt="Perspectiva interna">
  <img src="docs/img/cad_engrenagem.png" height="300" alt="Detalhe da transmissão por engrenagens">
</p>
<p align="center"><em>Perspectiva externa com cotas em milímetros, perspectiva interna e detalhe da transmissão por engrenagens.</em></p>

A pasta `cad/` contém a montagem da junta no Autodesk Inventor (`Montagem1_V1.iam`, projeto `Montagem1_V1.ipj`) e as peças: suporte do braço, antebraço, caixa e suporte do servo, engrenagens, mancal e célula de carga. Abra o arquivo `.ipj` antes da montagem para que o Inventor encontre as peças.

O torque foi dimensionado para um antebraço de 3 kg com centro de massa a 0,20 m (cerca de 5,9 N·m); o servo com a redução 2:1 fornece cerca de 7,85 N·m.

## Documentação

| Arquivo | Conteúdo |
|---|---|
| `docs/GUIA_DE_USO.md` | guia completo de uso: compilar, gravar, calibrar, operar e medir |
| `docs/ARQUITETURA_SOFTWARE.md` | tarefas, prioridades, sincronização e método de medição |
| `docs/PROTOCOLO.md` | protocolo serial entre ESP32 e computador |
| `docs/TESTES_BANCADA.md` | ligações, testes funcionais e ensaios temporais |
| `docs/GIT.md` | guia de git da equipe |

## Equipe

| Integrante | Nº USP |
|---|---|
| Eric Hyun Seok Kim | 14568584 |
| Guilherme Magalhães Viana | 14614394 |
| Gustavo de Sá Ferreira | 14755012 |
| Mateus Felipe de Oliveira | 14615843 |
| Newton Vicari da Silva | 14837503 |
| Vanier dos Santos Neto | 13689434 |

Docente: Prof. Dr. Jaime A. Mosquera-Sánchez.
