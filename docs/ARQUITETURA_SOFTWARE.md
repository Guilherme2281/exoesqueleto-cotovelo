# Arquitetura de software: versão sequencial × versão concorrente

## 1. Organização do código

| Arquivo | Conteúdo |
|---|---|
| `include/config.h` | pinos, períodos, deadlines, limites, modos |
| `include/sistema.h` / `src/sistema.cpp` | **todas as funcionalidades**, iguais nas duas versões: leitura do potenciômetro, PID, rotina, célula de carga, comunicação, segurança e instrumentação |
| `src/exec_rtos.cpp` | **executivo concorrente**: tarefas FreeRTOS |
| `src/exec_superloop.cpp` | **executivo sequencial**: laço único |
| `include/estatisticas.h` | medição de período, jitter, tempo de execução, tempo de resposta e deadlines, usada igualmente pelas duas versões |
| `include/hx711_simples.h` | leitura não bloqueante do HX711 e marca de tempo da borda do DOUT |

A versão é escolhida pelo ambiente do PlatformIO (`platformio.ini`):

| Ambiente | Versão |
|---|---|
| `rtos` | concorrente, comunicação no núcleo 0 e controle no núcleo 1 (versão final) |
| `rtos_1nucleo` | concorrente, com tudo no núcleo 1 (separa o efeito das prioridades do efeito do paralelismo) |
| `superloop` | sequencial |

Como as funcionalidades são as mesmas, a comparação mede apenas o efeito da **organização da execução**.

## 2. Versão concorrente (FreeRTOS)

| Tarefa | Função | Ativação | T | D | Prioridade | Núcleo | Lê de → escreve em |
|---|---|---|---|---|---|---|---|
| Task_DeadMan | termina o tratamento da emergência e faz a varredura redundante dos botões | ISR → semáforo binário (+ timeout de 20 ms) | — | 5 ms (RT3) | 5 | 1 | botões → PWM, eventos |
| Task_LerSens | lê e filtra o potenciômetro (média móvel de 4); verifica limites e salto do sensor | periódica | 5 ms | 3 ms | 4 | 1 | ADC → mailbox `pos` |
| Task_ExecPID | PID de posição, anti-windup, zona morta, erro de seguimento | periódica | 10 ms | 5 ms | 3 | 1 | `pos`, `ref`, `cfg` → PWM |
| Task_RotFisio | gera a referência (homing, rampa, senoide) | notificação (gatilho) e depois periódica | 20 ms | 20 ms | 2 | 1 | `pos`, `rotina` → mailbox `ref` |
| Task_LerCell | lê o HX711, faz tara e calibração e dispara o gatilho | periódica | 12 ms | 8 ms | 2 | 1 | HX711 → mailbox `forca`, notificação |
| Task_Comunic | comandos, eventos, telemetria (50 Hz) | periódica | 20 ms | 20 ms | 1 | 0 | tudo → UART |

As prioridades seguem o **rate monotonic** (menor período, maior prioridade). A segurança fica acima de todas.

**Mecanismos usados e por quê:**

| Mecanismo | Onde | Por quê |
|---|---|---|
| Fila de 1 posição com `xQueueOverwrite`/`xQueuePeek` (mailbox) | `pos`, `ref`, `forca` | o consumidor só precisa do valor **mais recente**; o produtor nunca bloqueia |
| Fila de 32 eventos com `xQueueSend(..., 0)` | eventos → comunicação | não bloqueia quem gera o evento; se a fila encher, conta a perda (`eventos_perdidos`) |
| Mutex `mtx_cfg` | ganhos, calibração, rotina | estruturas com vários campos, escritas pela comunicação (núcleo 0) e lidas pelo controle (núcleo 1). O PID usa `timeout = 0`: com o mutex ocupado, usa a cópia anterior e nunca espera |
| Mutex `mtx_serial` | UART | garante que linhas de origens diferentes não se misturem |
| Semáforo binário | ISR do botão → Task_DeadMan | a ISR faz o mínimo e acorda a tarefa de maior prioridade |
| Notificação de tarefa | LerCell → RotFisio | evento 1-para-1, mais leve que um semáforo |
| Seção crítica `portMUX` | estado + escrita do PWM (`aplicar_saida`) | impede que a ISR de emergência interrompa entre "verificar o estado" e "escrever o PWM" (vale entre núcleos) |
| `xTaskDelayUntil` | tarefas periódicas | período absoluto, sem deriva acumulada |
| Afinidade de núcleo | controle no núcleo 1, comunicação no 0 | a UART e o processamento de comandos não disputam CPU com o controle |

**Corte do motor:** R_EN e L_EN estão fixos em 5 V, então não há pino de enable. Na emergência, a própria ISR:
1. desliga os pinos RPWM/LPWM do periférico LEDC pela matriz de GPIO (`gpio_matrix_out`, função da ROM);
2. força nível baixo no registrador de GPIO.

Isso leva cerca de 1 µs. Depois a Task_DeadMan zera o duty do LEDC e gera os eventos. O `RESET` religa os pinos ao LEDC com duty 0.

## 3. Versão sequencial (superloop)

```
loop():
  verificar_botoes()                  dead man e emergência por varredura
  se houve emergência: processar_emergencia()
  se venceu  5 ms: job_lersens()
  se venceu 10 ms: job_pid()
  se venceu 20 ms: job_rotfisio()
  se venceu 12 ms: job_lercell()
  se venceu 20 ms: job_comunic()      UART (bloqueante), eventos, telemetria, CARGA
```

É um executivo cíclico com agenda por tempo (`esp_timer`). Ele não usa tarefas, filas, mutexes, semáforos ou notificações: os mesmos pontos de comunicação viram variáveis simples, porque nada roda ao mesmo tempo.

Limitações da referência sequencial:
- **Não há preempção.** Se uma função demora, todas as outras esperam. Os casos mais longos são a `job_comunic` quando a UART está cheia (cerca de 87 µs por byte depois que a FIFO de 128 bytes enche) ou com `CARGA`. O tempo de resposta de cada função soma o das que rodaram antes na mesma volta.
- **O dead man só é visto uma vez por volta do laço.** Uma ISR **apenas marca** o instante da borda, para medir esse atraso com o mesmo método da versão RTOS. Ela não corta o motor.
- Um pulso do botão mais curto que uma volta do laço pode passar despercebido. Esses casos são contados em `bordas_botao_perdidas`.
- Só um núcleo é usado.
- O `STATS` é recusado durante a rotina, porque pararia o laço por ~130 ms.
- A aplicação admite uma versão sequencial, mas ela só é segura enquanto **toda** função for curta. Um único trecho bloqueante compromete a segurança.

## 3b. Comunicação por cabo e por Bluetooth (esta versão)

| Item | Como é |
|---|---|
| Canais | UART0 (cabo USB) e Bluetooth clássico SPP, ativos ao mesmo tempo |
| Quem trata | a mesma `job_comunic()`: lê os dois canais (um buffer de linha por canal, até 256 bytes por canal a cada ativação) e envia cada linha aos dois |
| Pilha do Bluetooth | tarefas do controlador e do Bluedroid fixas no **núcleo 0** (configuração do core Arduino). Na versão `rtos` ficam junto da comunicação e **longe do controle** (núcleo 1) |
| Envio sem travar | sem cliente: retorna na hora. Fila do Bluetooth cheia: a biblioteca espera até 1 s, então depois de uma falha o Bluetooth fica 2 s sem tentar (`falhas_envio`) |
| Perda de conexão | gera `BT_DESCONECTADO`. **Nenhuma proteção depende do Bluetooth**: dead man e botão de emergência são físicos e ligados na ESP32 |
| Memória | Bluetooth ocupa ~1,1 MB de programa e ~45 KB de RAM, por isso a tabela de partições `huge_app.csv` (3 MB de programa, sem OTA) |

**Atenção ao superloop com Bluetooth.** Se a fila do Bluetooth encher, o envio espera até 1 s **com o laço inteiro parado**: sem PID e sem a varredura do dead man. Na versão RTOS só a `Task_Comunic` espera. É um bom exemplo para o relatório. **Não opere o superloop com Bluetooth no braço de ninguém.**

## 4. Requisitos temporais (definição final)

| ID | Requisito | Limite | Como é medido (só pela ESP32) |
|---|---|---|---|
| RT1 | Latência da borda do DOUT do HX711 (dado pronto) até a primeira atuação do PID | ≤ 60 ms | ISR na borda de descida do DT grava `esp_timer`; o PID calcula a diferença depois de escrever no LEDC → `S,RT1` e evento `RT1_US` |
| RT2 | ExecPID: período de 10 ms, jitter p99 ≤ 1 ms, 0 deadlines perdidos (D = 5 ms) em 10 min | — | `estatisticas.h` com timestamps de início e fim e liberação teórica → `S,ExecPID` |
| RT3 | Borda do botão (dead man / emergência) até os pinos de PWM em nível baixo | ≤ 5 ms | ISR do botão grava `esp_timer`; no corte grava de novo → `S,RT3` e evento `RT3_US` |

**Mudança em relação à entrega preliminar:** a tabela de requisitos da preliminar dizia que o PID tinha T = 20 ms, enquanto a tabela de tarefas e o código usavam 10 ms. Fica valendo **T = 10 ms**: é o valor implementado, e a malha de posição precisa de pelo menos 10 amostras dentro da constante de tempo mecânica do motor.

**Limitações do método (sem osciloscópio):**
- A latência entre a borda elétrica e a entrada na ISR (~2 a 5 µs) não é medida. Ela é igual nas duas versões, então não afeta a comparação.
- O tempo de execução na versão RTOS é medido "de parede": inclui eventuais preempções por tarefas de prioridade maior.
- Na versão RTOS a liberação teórica vem do tick do FreeRTOS (convertido em µs a partir do primeiro despertar da tarefa). Para não acumular deriva entre o tick e o `esp_timer`:
  - a âncora é recuada sempre que a estimativa passa do início real;
  - ela é avançada quando, em 200 ativações seguidas, o menor atraso de início fica acima de 100 µs.
  Consequência: atrasos **constantes** acima de 100 µs não aparecem no "atraso de início". Os picos (jitter, resposta máxima, deadlines) não são afetados.
- No superloop a liberação teórica é o próprio horário da agenda (exato).

## 5. Ensaios para a comparação

Rodar cada cenário nas três versões com `interface/ensaio.py` (ver o cabeçalho do script):

| Cenário | Comando | O que mostra |
|---|---|---|
| baseline | `temporal --cenario baseline --sem-telemetria` | referência sem comunicação |
| telemetria | `temporal --cenario telemetria` | efeito da UART (50 Hz) |
| carga | `temporal --cenario carga8ms --carga 8000` | comportamento sob carga: 8 ms de processamento extra a cada 20 ms na comunicação |
| rotina | `temporal --cenario rotina --rotina 15,40,60,10` | motor em movimento |
| RT3 | `rt3 --n 30` (e `--carga 8000`) | resposta do dead man |
| RT1 | `rt1 --n 20` | célula de carga até o PWM |

Depois, `python ensaio.py comparar` monta a tabela.

**Efeito do Bluetooth:** repita o cenário `telemetria` com o `ensaio.py` conectado pela porta Bluetooth. O canal (`usb` ou `bt`) é gravado junto com o resultado e aparece na tabela comparativa. O que se espera:
- `rtos`: sem diferença no PID, porque o rádio está no núcleo 0;
- `rtos_1nucleo`: pouca diferença, pelas prioridades;
- `superloop`: diferença visível.

**Resultado esperado** (a confirmar no hardware):
- **rtos:** jitter do PID na casa das dezenas de µs, sem deadlines perdidos, igual com ou sem carga (a carga fica no núcleo 0).
- **rtos_1nucleo:** praticamente o mesmo resultado. Mostra que a **prioridade/preempção** sozinha já protege o controle; o segundo núcleo só deixa folga.
- **superloop:** com telemetria, o jitter já cresce. Com carga de 8 ms, jitter e tempo de resposta chegam a vários ms, há deadlines perdidos na LerSens e no PID, e o RT3 cresce até a duração de uma volta do laço.
