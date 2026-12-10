# Protocolo de comunicação ESP32 ↔ PC

- **Meio físico:** dois canais ao mesmo tempo, com o **mesmo protocolo**:
  - **cabo USB** (UART0 da ESP32), 115200 baud, 8N1;
  - **Bluetooth clássico SPP** (porta serial sem fio). Nome do aparelho: `Exoesqueleto-SEM0544` (`NOME_BLUETOOTH` no `config.h`). No PC vira uma porta COM.
- **Regras dos dois canais:**
  - comandos são aceitos por qualquer canal, cada um com seu próprio buffer de linha (bytes dos dois não se misturam);
  - tudo o que a ESP32 envia vai para os dois;
  - sem nenhum aparelho conectado no Bluetooth, nada é enviado por ele (não custa tempo).
- **Bluetooth com sinal ruim:** a biblioteca espera até 1 s quando a fila de envio dela (32 pacotes) enche. Depois de uma falha, o Bluetooth fica **2 s sem tentar** enviar, e as linhas desse intervalo são contadas em `falhas_envio`. A USB não é afetada.
- **Formato:** texto ASCII, uma mensagem por linha terminada em `\n`, campos separados por vírgula. O primeiro campo é o tipo da mensagem.
- **Quem trata:** a função `job_comunic()` (src/sistema.cpp), chamada a cada 20 ms. Na versão RTOS ela roda na `Task_Comunic` (prioridade 1, núcleo 0); no superloop, no próprio laço. A cada ativação ela lê os comandos recebidos, esvazia a fila de eventos e envia uma linha de telemetria.
- Como é texto, dá para testar pelo Monitor Serial do PlatformIO, sem a interface.

## ESP32 → PC

| Tipo | Formato | Quando |
|---|---|---|
| `T` telemetria | `T,t_ms,estado,ang,ref,forca,pwm,rep,pot_mv` | periódica, 50 Hz (desliga com `TELEM,0`) |
| `E` evento | `E,t_ms,NOME,valor` | quando acontece |
| `A` aceito | `A,COMANDO[,detalhe]` | resposta a um comando |
| `N` recusado | `N,COMANDO,motivo` | resposta a um comando |
| `I` informação | `I,BOOT,...` / `I,CFG,...` / `I,MODO,...` / `I,ROTINA,...` | no boot e com `CFG` |
| `S` estatística | ver abaixo | resposta a `STATS` |

`estado` ∈ `PARADO`, `AGUARDANDO`, `EXECUTANDO`, `EMERGENCIA`. `ang` e `ref` em graus, `forca` em N, `pwm` de −1023 a 1023, `rep` = repetição atual, `pot_mv` = tensão do potenciômetro (0 na simulação).

`I,BOOT` e `I,MODO` também trazem `bt=0|1` (`I,BOOT` traz ainda o `bt_nome`). `I,MODO` informa a versão gravada: `exec=rtos|superloop`, `nucleo_comunic` (0 ou 1; no superloop é sempre 1, porque tudo roda no mesmo núcleo), `sim`, `deadman`, `celula`, `tara_ok`, `celula_ok` e `carga_us`.

**Eventos:**

| Evento | Valor |
|---|---|
| `BOOT` | — |
| `EMERG_DEADMAN`, `EMERG_BOTAO` | — |
| `EMERG_LIMITE` | ângulo |
| `EMERG_SENSOR` (salto brusco na leitura do potenciômetro) | tensão (mV) |
| `EMERG_SEGUIMENTO` (erro > 15° por mais de 1 s) | erro (°) |
| `EMERG_HOMING` (não saiu da zona cega em 5 s) | ângulo |
| `HOMING_INICIO` / `HOMING_FIM` | — / ângulo de saída |
| `GATILHO` | força (N) |
| `ROTINA_INICIO`, `ROTINA_REP`, `ROTINA_FIM`, `ROTINA_ABORT` | nº da repetição |
| `RT1_US` | latência borda do DOUT do HX711 → primeira atuação do PID (µs) |
| `RT3_US` | latência borda do botão → pinos de PWM em nível baixo (µs) |
| `TARA_OK` | tara (contagens) |
| `CALFORCA_OK` | escala calculada (contagens/N) |
| `CELULA_FALHA` | HX711 sem dado novo há mais de 500 ms |
| `RESET` | — |
| `BT_CONECTADO` / `BT_DESCONECTADO` | — (um aparelho abriu/fechou a porta Bluetooth) |

**Estatísticas (`STATS`):**
```
S,<função>,n,T_us,per_med,per_min,per_max,jit_max,jit_p99,exec_med,exec_max,D_us,deadlines_perdidos,atrasos,resp_med,resp_max,atraso_ini_max
S,RT1,n,ultimo_us,medio_us,max_us,min_us
S,RT3,n,ultimo_us,medio_us,max_us,min_us
S,RT3T,n,ultimo_us,medio_us,max_us,min_us
S,CPU,janela_us,ocupacao_controle_pct,ocupacao_comunic_pct
S,COM,eventos_perdidos,linhas_descartadas,bordas_botao_perdidas,telemetria_enviadas,comandos_recebidos,linhas_longas,carga_us
S,BT,cliente_conectado,linhas_enviadas,falhas_envio,comandos_recebidos
S,STACK,<tarefa>,bytes_livres_minimos          (só na versão RTOS)
```
- `<função>` ∈ `LerSens`, `ExecPID`, `RotFisio`, `LerCell`, `Comunic`.
- Período e jitter são medidos de início a início. `exec` = fim − início. `resp` = fim − liberação teórica. `atraso_ini` = início − liberação teórica.
- Deadline perdido = `resp > D`. `atrasos` = `resp > T`, ou seja, a próxima liberação já tinha passado.
- O `jit_p99` tem resolução de 10 µs até 2 ms e de 100 µs de 2 a 22 ms.
- `RT3T` = da borda do botão até o fim do tratamento da emergência (evento gerado, duty do LEDC zerado).
- `CPU` = soma dos tempos de execução ÷ tempo desde o `ZERAR`. "Controle" = LerSens + ExecPID + RotFisio + LerCell.
- `COM`:
  - `eventos_perdidos` = fila de eventos cheia;
  - `linhas_descartadas` = UART ocupada por mais de 50 ms;
  - `bordas_botao_perdidas` = no superloop, a ISR viu a borda, mas a varredura não chegou a ver o botão solto;
  - `linhas_longas` = comando com mais de 127 caracteres.

## PC → ESP32

| Comando | Efeito | Aceito em |
|---|---|---|
| `PING` | teste de comunicação | sempre |
| `START,ang_min,ang_max,periodo_s,reps,gatilho` | configura a rotina e vai para AGUARDANDO. Com `gatilho=1` espera força na célula de carga; com `0` começa na hora | PARADO, com o dead man pressionado |
| `STOP` | para e desliga o motor | AGUARDANDO / EXECUTANDO |
| `RESET` | sai da emergência e religa o PWM com duty 0 | EMERGENCIA |
| `PID,kp,ki,kd[,zm]` | ganhos e compensação de zona morta (em contagens de PWM) | sempre |
| `LIMPWM,v` | PWM máximo que o PID pode aplicar (0–1023). Padrão: 250 no hardware real, 1023 na simulação | sempre |
| `HOMEPWM,v` | PWM fixo usado para sair da zona cega no início da sessão (padrão 180) | sempre |
| `INVERTER,0/1` | inverte o sentido do motor por software (alternativa a trocar os fios) | fora de EXECUTANDO |
| `VELMAX,v` | pico de velocidade aceito nas rotinas, de 1 a 30 °/s (padrão 4). A rampa até o ângulo inicial acompanha na mesma proporção. **Não é salvo:** ao reiniciar volta a 4 °/s. Resposta `A,VELMAX,v` | fora de rotina |
| `LIMIAR,N` | força de gatilho | sempre |
| `TARA` | zera a célula de carga (média de 10 leituras; termina com o evento `TARA_OK`) | PARADO / EMERGENCIA, com o HX711 respondendo |
| `CALFORCA,N` | calibra a escala: com um peso conhecido de N newtons apoiado na célula, faz a média de 10 leituras e grava `escala = (bruto − tara) / N` (evento `CALFORCA_OK`) | depois da `TARA`, fora de rotina |
| `ESCALA,c` | define a escala direto (contagens por newton) | sempre |
| `CALMIN` / `CALMAX` | grava a tensão atual do pot como 0° (braço reto) / 90° | fora de EXECUTANDO, só no hardware real |
| `SALVAR` | grava ganhos, calibrações e limiar na flash (permanece após reiniciar) | fora de rotina |
| `PADRAO` | apaga a flash e volta aos valores padrão | fora de rotina |
| `CFG` | imprime a configuração e o modo | sempre |
| `TELEM,0/1` | desliga/liga a telemetria | sempre |
| `CARGA,us` | espera ocupada de `us` (0–15000) dentro da comunicação a cada 20 ms, para o ensaio sob carga | sempre |
| `STATS` / `ZERAR` | lê / zera as medições temporais | sempre. No superloop, `STATS` é recusado durante a rotina (ver abaixo) |
| `FORCA,N` | força simulada | só no modo simulação |
| `SIMPOS,graus` | força o ângulo simulado (teste de limite) | só no modo simulação |

**Validações do `START`:**
- 5 ≤ ang_min < ang_max ≤ 85;
- período entre 1 e 300 s;
- reps entre 1 e 200;
- velocidade de pico π·(ang_max − ang_min)/período ≤ limite atual (4 °/s por padrão; muda com `VELMAX`);
- junta entre −3° e 90° (abaixo de −3° = hiperestendida: recusado com `junta_hiperestendida`);
- dead man pressionado.

Com `gatilho=1` também é exigido:
- `TARA` feita;
- escala calibrada (diferente de 1,0);
- HX711 respondendo;
- força atual abaixo do limiar.

Caso contrário, o comando é recusado com `N,START,motivo`.

**Por que o superloop recusa `STATS` durante a rotina:** a resposta tem ~1,5 kB, que levam ~130 ms para sair a 115200 baud. No superloop o laço fica parado esse tempo inteiro, sem PID e sem varredura do dead man. Na versão RTOS só a `Task_Comunic` espera a UART. Esse é um exemplo concreto da diferença entre as duas arquiteturas.

As velocidades seguem equipamentos comerciais de CPM de cotovelo (Kinetec: 35 a 135 °/min em média). Velocidade média da senoide = 2·(ang_max − ang_min)/período.

## Exemplo de sessão
```
→ TARA
← A,TARA
← E,3999,TARA_OK,84211.0
→ START,15,80,87,3,1
← A,START
← T,15320,AGUARDANDO,14.03,14.00,0.12,0,0,2690
← E,16004,GATILHO,7.8
← E,16010,ROTINA_INICIO,0.0
← E,16012,RT1_US,18120.0
← T,16020,EXECUTANDO,14.10,14.12,7.80,95,0,2689
...
← E,277030,ROTINA_FIM,3.0
```
