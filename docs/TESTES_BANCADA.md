# Testes de bancada

## Ligações (as da placa soldada, iguais ao `config.h`)

| Componente | Pino do componente | ESP32 |
|---|---|---|
| Ponte H | RPWM | GPIO 27 |
| Ponte H | LPWM | GPIO 14 |
| Ponte H | R_EN e L_EN | 5 V fixos |
| Botão 1 (**emergência**) | alimentação / sinal | GPIO 19 / GPIO 21 |
| Botão 2 (**dead man's switch**) | alimentação / sinal | GPIO 5 / GPIO 18 |
| HX711 | SCK / DT | GPIO 12 / GPIO 13 |
| Potenciômetro | nível alto / nível baixo / cursor | GPIO 25 / GPIO 22 / GPIO 32 |
| Depuração (opcional) | alterna a cada ciclo do PID | GPIO 2 (LED da placa) |
| Depuração (opcional) | sobe quando a emergência foi tratada | GPIO 4 |

Os botões têm pull-down interno: solto = 0, pressionado = 1. Fio rompido lê 0, o que equivale a soltar o dead man (seguro).

## Preparação
1. Abra a pasta `Trabalho-de-Exoesqueleto` no VS Code com o PlatformIO. O `platformio.ini` fixa a plataforma `espressif32@6.9.0`.
2. Escolha o **ambiente** na barra inferior do VS Code (`env:rtos`, `env:rtos_1nucleo` ou `env:superloop`) e grave (Upload). O padrão é `rtos`.
3. `include/config.h`:
   - `MODO_SIMULACAO 0` para o hardware real ou `1` para testar só com a placa;
   - `USAR_DEADMAN 1`;
   - `USAR_CELULA 1`.
4. Abra o Monitor Serial a 115200. Devem aparecer `I,BOOT,...,exec=rtos,...`, `I,CFG`, `I,MODO` e linhas `T,...` a 50 Hz.
5. **Dead man pressionado:** segure o botão 2. Só com a ESP, use um jumper do GPIO 18 ao GPIO 5 (ou ao 3V3); tirar o jumper equivale a soltar.

## Célula de carga (uma vez, depois `SALVAR`)
1. Célula sem carga: `TARA` → `E,...,TARA_OK,<tara>` (~1 s).
2. Apoie um peso conhecido, por exemplo 1 kg = 9,81 N: `CALFORCA,9.81` → `E,...,CALFORCA_OK,<contagens/N>`.
3. Retire o peso: a telemetria deve mostrar ~0 N. Com o peso de novo, ~9,8 N.
4. `SALVAR` grava a escala. A **tara não é salva** (ela muda com a temperatura e a montagem): faça `TARA` a cada sessão.
5. Se o HX711 parar de responder, a ESP envia `E,...,CELULA_FALHA` e o `START` com gatilho é recusado com `celula_sem_resposta`.

## Roteiro de testes funcionais

Os testes 1 a 13 valem para as três versões.

| # | Teste | Como fazer | Resultado esperado |
|---|---|---|---|
| 1 | Boot e telemetria | só ligar | `I,BOOT`, `E,...,BOOT`, linhas `T,...,PARADO,...` |
| 2 | Comunicação | `PING` | `A,PING` |
| 3 | Validação | `START,15,200,60,3,0` e `START,15,80,5,3,0` | `N,START,angulos_fora_do_limite` e `N,START,rotina_rapida_demais` |
| 4 | Gatilho sem calibração | `START,15,40,60,1,1` antes da TARA | `N,START,faca_TARA_antes` |
| 5 | Rotina sem gatilho | `START,15,40,30,2,0` | `ROTINA_INICIO`, ângulo segue a referência, `ROTINA_REP`, `ROTINA_FIM` → PARADO |
| 6 | Gatilho da célula (RT1) | `TARA`, `CALFORCA`, `START,15,40,30,2,1`, depois fazer força | AGUARDANDO até a força; depois `GATILHO`, `ROTINA_INICIO` e `RT1_US` (≤ 60 000 µs) |
| 7 | STOP | durante a rotina, `STOP` | PARADO, `ROTINA_ABORT`, pwm = 0 |
| 8 | Dead man (RT3) | durante a rotina, **soltar o botão 2** | `EMERG_DEADMAN`, `RT3_US`, pwm = 0, motor para |
| 9 | Recuperação | segurar o botão 2 de novo, `RESET` | PARADO; `START` volta a funcionar |
| 10 | START sem dead man | botão 2 solto, `START,...` | `N,START,deadman_solto` |
| 11 | Botão de emergência | apertar o botão 1 (em qualquer estado) | `EMERG_BOTAO`, `RT3_US` |
| 12 | Limite de ângulo | simulação: durante a rotina, `SIMPOS,130` | `EMERG_LIMITE` |
| 13 | Persistência | `PID,...`, `SALVAR`, reiniciar a placa, `CFG` | ganhos mantidos (`PADRAO` volta ao original) |
| 14 | Bluetooth: conexão | parear, conectar a interface pela porta `COMx - Bluetooth` | `E,...,BT_CONECTADO`, telemetria chegando |
| 15 | Bluetooth: comandos | pelo Bluetooth, `PING`, `CFG`, uma rotina curta | mesmas respostas da USB |
| 16 | Cabo e Bluetooth juntos | interface no cabo e um terminal no Bluetooth; `STOP` pelo terminal durante a rotina | a rotina para; os dois veem os eventos |
| 17 | Perda do Bluetooth | durante uma rotina, desligar o Bluetooth do PC | `BT_DESCONECTADO` (visto pelo cabo); a rotina **continua**; o dead man continua funcionando |
| 18 | Alcance | afastar o PC até a telemetria falhar; `STATS` | `S,BT` com `falhas_envio` > 0; PID sem deadlines perdidos (versão `rtos`) |

## Ensaios temporais (comparação entre as versões)

Feche o Monitor Serial e a interface (a porta só abre em um programa). Instale as dependências:

```
cd interface
pip install -r requirements.txt
```

Para **cada** versão (`rtos`, `rtos_1nucleo`, `superloop`), grave a placa e rode:

```
python ensaio.py --porta COM5 temporal --cenario baseline --sem-telemetria --duracao 600
python ensaio.py --porta COM5 temporal --cenario telemetria --duracao 600
python ensaio.py --porta COM5 temporal --cenario carga8ms --carga 8000 --duracao 600
python ensaio.py --porta COM5 rt3 --n 30
python ensaio.py --porta COM5 rt3 --n 30 --carga 8000 --cenario carga8ms
python ensaio.py --porta COM5 rt1 --n 20
```

Depois: `python ensaio.py comparar`.

**Para medir o efeito do Bluetooth**, repita o cenário `telemetria` usando a porta Bluetooth:
```
python ensaio.py --porta COM8 temporal --cenario telemetria --duracao 600
```
A tabela separa os resultados por canal: `rtos [usb]` × `rtos [bt]`.

- Os resultados ficam em `interface/resultados/`.
- 600 s = os 10 min do RT2. Para um teste rápido, use `--duracao 60`.
- O cenário `--rotina 15,40,60,10` repete o ensaio com o motor em movimento. Segure o dead man o tempo todo.
- Os ensaios de RT3 movem o motor: faça-os sem o braço.

## Interface no PC
```
python interface_exo.py           # com a ESP32
python interface_exo.py --demo    # sem ESP32, para conhecer a interface
```
A interface tem:
- rotinas prontas e os botões INICIAR / PARAR / RESET;
- ganhos do PID, limiar, tara, calibração (inclusive "Peso conhecido" → `CALFORCA`);
- carga na comunicação, estatísticas temporais;
- gráficos de ângulo × referência, força e PWM, e log de eventos;
- gravação em CSV: a telemetria vai para um arquivo e os eventos e estatísticas para `<nome>_eventos.csv`.

## Antes de ligar no motor de verdade
1. `MODO_SIMULACAO 0`, ganhos baixos (padrão Kp = 10, Ki = Kd = 0) e o motor **sem o braço**.
2. Confira o sentido: com uma referência acima do ângulo atual, o ângulo tem que **subir**. Se descer, use `INVERTER,1` (ou `INVERTER,0`) e `SALVAR`.
3. Descubra a zona morta: aumente `ZM` até o motor começar a vencer o atrito (no ensaio de 28/11, só acima de PWM ~150).
4. Sintonize Kp, depois Ki e por último Kd, com amplitude pequena e período longo.
5. Se aparecer `EMERG_SEGUIMENTO`, o erro passou de 15° por mais de 1 s: ganho baixo demais, `LIMPWM` baixo demais ou sentido invertido.
