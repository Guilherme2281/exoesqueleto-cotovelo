#pragma once
// =============================================================================
//  config.h - Configuração geral do firmware do exoesqueleto (SEM0544)
//  Tudo que costuma ser alterado (pinos, períodos, limites, modos) fica aqui.
// =============================================================================
#include <Arduino.h>

// ----------------------------------------------------------------------------
//  MODOS DE OPERAÇÃO
// ----------------------------------------------------------------------------
// 1 = planta simulada dentro da ESP32 (teste só com a placa, sem motor/pot/HX711)
// 0 = hardware real (potenciômetro, HX711 e ponte H)
#ifndef MODO_SIMULACAO
#define MODO_SIMULACAO 0
#endif

// 1 = exige o botão de dead man's switch pressionado para mover o motor.
// Para testar sem os botões, ligue um jumper do GPIO 18 ao GPIO 5 (ou ao 3V3);
// isso equivale a "segurar o botão 2". NÃO coloque 0 com o exoesqueleto no braço.
#ifndef USAR_DEADMAN
#define USAR_DEADMAN 1
#endif

// 1 = usa a célula de carga (HX711). 0 = célula desativada: o firmware não lê o
// HX711, mantém o SCK em nível baixo e o gatilho por força fica indisponível
// (use START com gatilho = 0).
// Com a célula ativa, o START com gatilho só é aceito depois de TARA e de
// calibrar a escala (CALFORCA ou ESCALA), e se o HX711 estiver respondendo.
#ifndef USAR_CELULA
#define USAR_CELULA 1
#endif

// ----------------------------------------------------------------------------
//  VERSÃO DO PROGRAMA (normalmente escolhida pelo ambiente do platformio.ini)
// ----------------------------------------------------------------------------
// 0 = concorrente (FreeRTOS)   1 = sequencial (superloop)
#ifndef VERSAO_SEQUENCIAL
#define VERSAO_SEQUENCIAL 0
#endif
// ----------------------------------------------------------------------------
//  COMUNICAÇÃO SEM FIO
// ----------------------------------------------------------------------------
// 1 = Bluetooth clássico (porta serial sem fio, SPP) ligado JUNTO com a USB.
// Comandos são aceitos pelos dois canais; respostas, eventos e telemetria vão
// para os dois. 0 = só cabo USB (igual à versão sem Bluetooth).
#ifndef USAR_BLUETOOTH
#define USAR_BLUETOOTH 1
#endif
// Nome que aparece no PC/celular na hora de parear
#ifndef NOME_BLUETOOTH
#define NOME_BLUETOOTH "Exoesqueleto-SEM0544"
#endif

// Só na versão RTOS: núcleo da Task_Comunic. 0 = separada das tarefas de
// controle (padrão); 1 = no mesmo núcleo delas (isola o efeito das prioridades
// do efeito do paralelismo).
#ifndef NUCLEO_COMUNIC
#define NUCLEO_COMUNIC 0
#endif

// ----------------------------------------------------------------------------
//  PINOS - conforme a placa já soldada pela equipe de elétrica (Ligações.pdf)
// ----------------------------------------------------------------------------
// Ponte H (BTS7960 / IBT-2). R_EN e L_EN estão fixos em 5 V, então o motor é
// parado pelos pinos de PWM: na emergência os dois pinos são desligados do
// periférico LEDC e forçados a nível baixo direto no registrador de GPIO
// (dentro da própria ISR na versão RTOS). O RESET religa o LEDC.
#define PIN_RPWM      27
#define PIN_LPWM      14   // obs.: o GPIO14 pode dar pulsos curtos durante o boot
#define PIN_EN_PONTE  -1   // -1 = EN não ligado à ESP32. Se um dia ligarem, coloque o GPIO aqui

// Potenciômetro do servo alimentado por dois GPIOs
#define PIN_POT_VCC   25   // saída em nível alto (3,3 V)
#define PIN_POT_GND   22   // saída em nível baixo (GND)
#define PIN_POT       32   // cursor - ADC1_CH4

// HX711
#define PIN_HX_SCK    12   // obs.: GPIO12 é pino de strapping; funciona porque nada o puxa para alto no boot
#define PIN_HX_DT     13

// Botões alimentados por GPIO em nível alto, sinal com pull-down interno:
// solto = 0, pressionado = 1. Fio rompido também lê 0 (= solto), o que é seguro.
#define BOTAO_NIVEL_ATIVO  HIGH
#define PIN_BOT_DEADMAN       18 // Botão 2: segurar = pode mover; soltar = emergência
#define PIN_BOT_DEADMAN_ALIM   5
#define PIN_BOT_EMERG         21 // Botão 1: apertar = emergência
#define PIN_BOT_EMERG_ALIM    19

// Pinos de depuração (opcionais: as medições são todas feitas pela própria ESP32)
#define PIN_DBG_PID      2 // alterna a cada execução do PID (LED da placa)
#define PIN_DBG_DEADMAN  4 // sobe quando o tratamento da emergência termina

// ----------------------------------------------------------------------------
//  PWM DA PONTE H
// ----------------------------------------------------------------------------
#define PWM_FREQ    20000
#define PWM_RES     10
#define PWM_MAX     ((1 << PWM_RES) - 1)   // 1023
#define CANAL_RPWM  0
#define CANAL_LPWM  1

// ----------------------------------------------------------------------------
//  PERÍODOS (ms) E DEADLINES (us) DAS TAREFAS
// ----------------------------------------------------------------------------
#define T_LERSENS_MS    5
#define T_PID_MS        10
#define T_ROTFISIO_MS   20
#define T_LERCELL_MS    12   // 12,5 ms no projeto; o tick do FreeRTOS é 1 ms
#define T_TELEM_MS      20   // telemetria a 50 Hz

#define D_LERSENS_US    3000
#define D_PID_US        5000
#define D_ROTFISIO_US   20000
#define D_LERCELL_US    8000
#define D_COMUNIC_US    20000

// Carga artificial na comunicação (comando CARGA,us): espera ocupada dentro da
// função de comunicação a cada 20 ms, para o ensaio "comportamento sob carga".
#define CARGA_MAX_US    15000

// HX711 sem dado novo por mais que isto -> célula considerada sem resposta
#define HX_TIMEOUT_MS   500

// ----------------------------------------------------------------------------
//  LIMITES E SEGURANÇA
// ----------------------------------------------------------------------------
// Pontos de calibração do potenciômetro (comandos CALMIN / CALMAX)
// Montagem de 03/12/2026: o zero do pot foi ajustado e o braço reto (0°) não
// satura mais o ADC (bruto ~4000 de 4095), então a calibração é feita em 0°.
#define ANG_CAL_MIN      0.0f   // CALMIN: braço reto, 0° (conferir com goniômetro)
#define ANG_CAL_MAX     90.0f   // CALMAX: junta posicionada em 90° (conferir com goniômetro)
// Faixa de operação permitida para as rotinas.
#define ANG_LIM_MIN      5.0f   // menor ângulo aceito numa rotina (folga de 8° até a proteção)
#define ANG_LIM_MAX     85.0f   // maior ângulo aceito numa rotina
// Proteção: fora desta faixa, com o motor habilitado (AGUARDANDO ou EXECUTANDO,
// em QUALQUER fase da rotina) -> emergência. O limite inferior impede a
// HIPEREXTENSÃO (ângulo negativo). Fica abaixo de 0° (folga para ruído e
// calibração) e acima do ponto em que o ADC satura (~-5°, ver POT_SAT_MV),
// para a leitura ainda ser válida quando o corte acontece.
#define ANG_PROT_MIN    -3.0f
#define ANG_PROT_MAX    90.0f
// Leitura >= POT_SAT_MV = ADC saturado. Na montagem de 03/12 (0° = ~3015 mV,
// 25,4 mV/°) isso só acontece além de ~-5°, ou seja, braço HIPERESTENDIDO.
// Com o motor habilitado -> emergência; e o START é recusado nessa condição.
// (O homing da montagem antiga continua no código, mas não é mais acionado.)
#define POT_SAT_MV      3140.0f
// Leitura <= POT_SAT_MIN_MV = ADC no "chão" (~142 mV): abaixo disso a leitura
// não muda mais, então a ESP ficaria cega a uma flexão maior. Com o motor
// habilitado -> emergência; e o START é recusado. Se isso aparecer dentro da
// faixa de uso, o potenciômetro/engrenagem saiu de posição: reengrenar e recalibrar.
#define POT_SAT_MIN_MV  170.0f
#define PWM_HOME_PADRAO 180.0f   // o motor só vence o atrito acima de ~150
#define HOMING_TIMEOUT_MS 5000   // curto: se o sentido estiver errado, empurra contra o batente
// Falha do sensor: variação de uma leitura para a seguinte (5 ms) maior que isto
// -> emergência. Em uso normal (<= 4 °/s) a variação é de ~0,4 mV por amostra.
#define SALTO_MAX_MV    300.0f
// Erro de seguimento: |referência - ângulo| acima disto por mais que o tempo
// abaixo -> emergência (sensor travado/saturado, motor invertido ou bloqueado).
#define ERRO_SEG_MAX_GRAUS 15.0f
#define ERRO_SEG_TEMPO_MS  1000
// Velocidades baseadas em equipamentos comerciais de CPM de cotovelo
// (Kinetec: 35 a 135 °/min = 0,6 a 2,25 °/s em média).
// Na senoide, velocidade de pico = pi*(ang_max-ang_min)/período e
// velocidade média = 2*(ang_max-ang_min)/período = pico * 2/pi.
#define VEL_APROX_DPS   3.0f    // rampa até o ponto inicial (graus/s), com o limite padrão
#define VEL_MAX_ROTINA_DPS 4.0f // pico máximo aceito por PADRÃO (rotinas típicas: ~3 °/s)
// O comando VELMAX muda o pico máximo aceito até a ESP reiniciar (NÃO é salvo:
// ao ligar, volta sempre para VEL_MAX_ROTINA_DPS). A rampa de aproximação
// acompanha na mesma proporção. Teto absoluto do comando:
#define VEL_MAX_ABS_DPS 30.0f   // demonstração (03/12): acima de ~12 °/s pode vibrar
#define PERIODO_MAX_S   300.0f  // ciclo mais longo aceito (s)
#define N_MEDIA_POT     4       // tamanho da média móvel do potenciômetro

// ----------------------------------------------------------------------------
//  VALORES PADRÃO (sobrescritos pelo que estiver salvo na flash/NVS)
// ----------------------------------------------------------------------------
#if MODO_SIMULACAO
  #define KP_PADRAO   100.0f
  #define KI_PADRAO   80.0f
  #define KD_PADRAO   1.5f
  #define ZM_PADRAO   80.0f     // compensação de zona morta (contagens de PWM)
  #define PWM_LIM_PADRAO 1023.0f  // PWM máximo que o PID pode aplicar
  #define INVERTER_PADRAO 0.0f
#else
  // Ganhos conservadores para o primeiro teste no hardware real: sintonizar!
  #define KP_PADRAO   10.0f
  #define KI_PADRAO   0.0f
  #define KD_PADRAO   0.0f
  #define ZM_PADRAO   0.0f
  #define PWM_LIM_PADRAO 250.0f   // ~25% do PWM: testes iniciais lentos (comando LIMPWM)
  #define INVERTER_PADRAO 1.0f    // motor invertido: confirmado no ensaio de 28/11/2026 20:11 (CSV)
#endif
// Montagem de 03/12/2026 (zero do pot ajustado pela mecânica). Medido na
// bancada em 03/12 15:32 com goniômetro: braço reto (0°) = 2956 mV, 90° = 674 mV
// -> 25,4 mV por grau; a FLEXÃO DIMINUI a leitura. Braço completamente dobrado
// = bruto ~40 (~170 mV) -> ~110°. Recalibrar (CALMIN/CALMAX) se o pot for remontado.
#define ADC_MIN_PADRAO_MV  2956.0f  // pot em 0° (braço reto)
#define ADC_MAX_PADRAO_MV   674.0f  // pot em 90°
#define LIMIAR_FORCA_N     5.0f     // força que dispara a rotina (gatilho)
#define ESCALA_HX_PADRAO   1.0f     // contagens por newton. 1,0 = NÃO calibrada (START com gatilho é recusado)

// ----------------------------------------------------------------------------
//  PLANTA SIMULADA (só usada com MODO_SIMULACAO = 1)
// ----------------------------------------------------------------------------
#define SIM_VEL_MAX_DPS  150.0f  // velocidade da junta com PWM máximo
#define SIM_TAU_S        0.06f   // constante de tempo mecânica
#define SIM_ZONA_MORTA   0.08f   // fração do PWM que não vence o atrito
#define SIM_RUIDO_GRAUS  0.2f    // ruído de medida
