// =============================================================================
//  Exoesqueleto de cotovelo para fisioterapia - SEM0544 Sistemas Embarcados
//  sistema.cpp - funcionalidades COMUNS às versões sequencial e concorrente
//
//  Cada job_xxx() executa UMA ativação da funcionalidade e retorna.
//  Quem decide QUANDO chamar cada uma é o executivo:
//    exec_rtos.cpp       -> tarefas FreeRTOS com prioridades e xTaskDelayUntil
//    exec_superloop.cpp  -> laço único com agenda por tempo
//
//  Os mecanismos de comunicação entre funcionalidades (mailbox, mutex, fila de
//  eventos, notificação, aviso de emergência) têm duas implementações, escolhidas
//  aqui por VERSAO_SEQUENCIAL: primitivas do FreeRTOS na versão concorrente e
//  variáveis simples na sequencial (não há concorrência entre as funções).
//
//  Máquina de estados:
//    PARADO --START--> AGUARDANDO --(força > limiar ou START sem gatilho)--> EXECUTANDO
//    EXECUTANDO --(fim da rotina / STOP)--> PARADO
//    qualquer estado --(dead man solto / botão de emergência / limite / falha)--> EMERGENCIA
//    EMERGENCIA --RESET--> PARADO
//
//  Protocolo de comunicação: docs/PROTOCOLO.md
// =============================================================================
#include "sistema.h"
#include <Preferences.h>
#include "soc/gpio_struct.h"
#include "soc/gpio_sig_map.h"
#include "rom/gpio.h"
#include "hx711_simples.h"
#if USAR_BLUETOOTH
#include <BluetoothSerial.h>
#endif

// Escrita direta nos registradores de GPIO (rápida e segura dentro da ISR).
// Válido para pinos < 32, que é o caso de todos os pinos usados aqui.
#define GPIO_ALTO(p)  (GPIO.out_w1ts = (1UL << (p)))
#define GPIO_BAIXO(p) (GPIO.out_w1tc = (1UL << (p)))
#define GPIO_LER(p)   ((GPIO.in >> (p)) & 1UL)
#define BOT_PRESSIONADO_REG(p) (GPIO_LER(p) == (BOTAO_NIVEL_ATIVO == HIGH ? 1UL : 0UL))

// Relógio de 32 bits em us para latências (volta a cada ~71 min; as diferenças
// continuam corretas). 32 bits = leitura/escrita atômica entre tarefas e ISR.
// O valor 0 é reservado para "sem marca".
static inline uint32_t IRAM_ATTR agora_us32() {
  uint32_t t = (uint32_t)esp_timer_get_time();
  return t ? t : 1;
}

// ----------------------------------------------------------------------------
//  Tipos
// ----------------------------------------------------------------------------
enum Estado : uint8_t { PARADO = 0, AGUARDANDO, EXECUTANDO, EMERGENCIA };
static const char *NOME_ESTADO[] = {"PARADO", "AGUARDANDO", "EXECUTANDO", "EMERGENCIA"};

enum CodEvento : uint8_t {
  EV_BOOT = 0, EV_EMERG_DEADMAN, EV_EMERG_BOTAO, EV_EMERG_LIMITE,
  EV_GATILHO, EV_ROTINA_INICIO, EV_ROTINA_REP, EV_ROTINA_FIM, EV_ROTINA_ABORT,
  EV_RT1, EV_RT3, EV_TARA_OK, EV_RESET, EV_EMERG_SENSOR, EV_EMERG_SEGUIMENTO,
  EV_HOMING_INICIO, EV_HOMING_FIM, EV_EMERG_HOMING, EV_CALFORCA_OK, EV_CELULA_FALHA,
  EV_BT_CONECTADO, EV_BT_DESCONECTADO
};
static const char *NOME_EVENTO[] = {
  "BOOT", "EMERG_DEADMAN", "EMERG_BOTAO", "EMERG_LIMITE",
  "GATILHO", "ROTINA_INICIO", "ROTINA_REP", "ROTINA_FIM", "ROTINA_ABORT",
  "RT1_US", "RT3_US", "TARA_OK", "RESET", "EMERG_SENSOR", "EMERG_SEGUIMENTO",
  "HOMING_INICIO", "HOMING_FIM", "EMERG_HOMING", "CALFORCA_OK", "CELULA_FALHA",
  "BT_CONECTADO", "BT_DESCONECTADO"
};

struct Evento {
  uint32_t t_ms;
  CodEvento cod;
  float valor;
};

struct Config {
  float kp, ki, kd, zm;          // ganhos do PID e compensação de zona morta
  float cal_min_mv, cal_max_mv;  // tensão do pot em ANG_CAL_MIN e ANG_CAL_MAX
  float limiar_n;                // força de gatilho (N)
  float pwm_lim;                 // PWM máximo que o PID pode aplicar (0 a PWM_MAX)
  float inverter;                // 1 = inverte o sentido do motor (em vez de trocar fios)
  float pwm_home;                // PWM fixo para sair da zona cega (início da sessão)
  float escala_hx;               // contagens do HX711 por newton
};

struct Rotina {
  float ang_min, ang_max;  // graus
  float periodo_s;         // período de um ciclo de flexão/extensão
  uint16_t reps;           // número de repetições
  bool gatilho;            // true = espera força na célula de carga
};

// ----------------------------------------------------------------------------
//  Estado global
// ----------------------------------------------------------------------------
static portMUX_TYPE mux_estado = portMUX_INITIALIZER_UNLOCKED;
static volatile Estado g_estado = PARADO;
static volatile CodEvento g_motivo_emerg = EV_EMERG_BOTAO;
static volatile float g_valor_emerg = 0;

// Instrumentação do RT3 (tudo medido pela própria ESP32)
static volatile uint32_t g_t_borda_us = 0;  // borda do botão vista pela ISR (0 = nenhuma)
static volatile uint32_t g_t_corte_us = 0;  // instante em que os pinos de PWM foram cortados
static volatile bool g_pwm_cortado = false;

// Saída do motor (escritas só em aplicar_saida(), dentro de mux_estado)
static volatile int g_pwm = 0;

static Config g_cfg;
static Rotina g_rotina = {15.0f, 80.0f, 87.0f, 3, true};
static volatile uint16_t g_rep = 0;
static volatile float g_pot_mv = 0;
static volatile bool g_pot_saturado = false;  // junta na zona cega (extensão completa)
static volatile bool g_pot_chao = false;      // leitura no mínimo do ADC (flexão além do que dá para medir)
static volatile bool g_homing = false;        // saindo da zona cega com PWM fixo
static volatile bool g_fase_inicial = false;  // subindo até o ângulo inicial: limite inferior liberado
static volatile bool g_telemetria = true;
static volatile uint32_t g_t_gatilho_us = 0;  // borda do DOUT da amostra que disparou a rotina
static volatile uint32_t g_carga_us = 0;      // carga artificial na comunicação
// Pico de velocidade aceito numa rotina (°/s). Comando VELMAX; não é salvo.
static volatile float g_vel_max = VEL_MAX_ROTINA_DPS;

// Célula de carga
static volatile bool g_pedido_tara = false;
static volatile bool g_tara_ok = false;
static volatile float g_pedido_calforca_n = 0;   // > 0 = calibração pendente com este peso
static volatile int32_t g_hx_bruto = 0;
static volatile uint32_t g_t_ult_hx_ms = 0;
static volatile bool g_celula_falha_avisada = false;

#if MODO_SIMULACAO
static volatile float g_forca_sim = 0.0f;
static volatile float g_sim_pos_forcada = NAN;
#endif

// Estatísticas temporais
EstatTarefa est_lersens, est_pid, est_rotfisio, est_lercell, est_comunic;
static MedLatencia lat_rt1;    // borda do DOUT do HX711 -> primeira atuação do PID
static MedLatencia lat_rt3;    // borda do botão -> pinos de PWM em nível baixo
static MedLatencia lat_rt3t;   // borda do botão -> tratamento completo (eventos, PWM zerado no LEDC)
static volatile int64_t g_t_zerar_us = 0;

// Contadores de perdas (item "comunicação": buffers, perdas e falhas)
static volatile uint32_t g_eventos_perdidos = 0;   // fila de eventos cheia
static volatile uint32_t g_linhas_descartadas = 0; // UART ocupada (mutex) -> linha não enviada
static volatile uint32_t g_botao_perdidos = 0;     // borda vista pela ISR, mas a varredura não pegou (superloop)
static volatile uint32_t g_telem_enviadas = 0;
static volatile uint32_t g_cmds_recebidos = 0;
static volatile uint32_t g_linhas_longas = 0;

static Preferences prefs;
static HX711Simples hx;

// Bluetooth (SPP = porta serial sem fio). Funciona junto com a USB: os comandos
// são aceitos dos dois canais e tudo o que a ESP envia vai para os dois.
#if USAR_BLUETOOTH
static BluetoothSerial SerialBT;
static bool g_bt_cliente = false;                 // há um PC/celular conectado
static volatile uint32_t g_bt_linhas = 0;         // linhas enviadas pelo Bluetooth
static volatile uint32_t g_bt_falhas = 0;         // envios que não couberam na fila do Bluetooth
static volatile uint32_t g_bt_cmds = 0;           // comandos recebidos pelo Bluetooth
static uint32_t g_bt_t_falha_ms = 0;
static bool g_bt_em_pausa = false;                // após uma falha, 2 s sem tentar enviar
#endif

// ============================================================================
//  Mecanismos de comunicação entre funcionalidades
// ============================================================================
#if !VERSAO_SEQUENCIAL
// ---- Versão concorrente: primitivas do FreeRTOS ----
// Mailboxes = filas de 1 posição, sempre com o valor mais recente
static QueueHandle_t fila_pos = NULL, fila_ref = NULL, fila_forca = NULL;
static QueueHandle_t fila_eventos = NULL;   // eventos para a comunicação
SemaphoreHandle_t sem_deadman = NULL;       // semáforo binário ISR -> Task_DeadMan
static SemaphoreHandle_t mtx_cfg = NULL;    // protege g_cfg e g_rotina
static SemaphoreHandle_t mtx_serial = NULL; // protege a UART
static TaskHandle_t h_rotfisio = NULL;
static TaskHandle_t *h_tarefas = NULL;
static int n_tarefas = 0;

static void mb_criar() {
  fila_pos = xQueueCreate(1, sizeof(float));
  fila_ref = xQueueCreate(1, sizeof(float));
  fila_forca = xQueueCreate(1, sizeof(float));
  fila_eventos = xQueueCreate(32, sizeof(Evento));
  sem_deadman = xSemaphoreCreateBinary();
  mtx_cfg = xSemaphoreCreateMutex();
  mtx_serial = xSemaphoreCreateMutex();
}
static inline void pos_escrever(float v) { xQueueOverwrite(fila_pos, &v); }
static inline bool pos_ler(float &v) { return xQueuePeek(fila_pos, &v, 0) == pdTRUE; }
static inline void ref_escrever(float v) { xQueueOverwrite(fila_ref, &v); }
static inline bool ref_ler(float &v) { return xQueuePeek(fila_ref, &v, 0) == pdTRUE; }
static inline void forca_escrever(float v) { xQueueOverwrite(fila_forca, &v); }
static inline bool forca_ler(float &v) { return xQueuePeek(fila_forca, &v, 0) == pdTRUE; }

static inline bool cfg_travar(uint32_t ms) {
  return xSemaphoreTake(mtx_cfg, ms == UINT32_MAX ? portMAX_DELAY : pdMS_TO_TICKS(ms)) == pdTRUE;
}
static inline void cfg_liberar() { xSemaphoreGive(mtx_cfg); }
static inline bool serial_travar() { return xSemaphoreTake(mtx_serial, pdMS_TO_TICKS(50)) == pdTRUE; }
static inline void serial_liberar() { xSemaphoreGive(mtx_serial); }

static void enviar_evento(CodEvento cod, float valor = 0.0f) {
  Evento ev = {(uint32_t)millis(), cod, valor};
  if (xQueueSend(fila_eventos, &ev, 0) != pdTRUE) g_eventos_perdidos++;  // nunca bloqueia
}
static bool receber_evento(Evento &ev) { return xQueueReceive(fila_eventos, &ev, 0) == pdTRUE; }

static inline void sinalizar_inicio_rotina() { if (h_rotfisio) xTaskNotifyGive(h_rotfisio); }
static inline void avisar_emergencia() { xSemaphoreGive(sem_deadman); }
static inline void IRAM_ATTR avisar_emergencia_isr(BaseType_t *acordou) {
  xSemaphoreGiveFromISR(sem_deadman, acordou);
}
bool emergencia_pendente() { return false; }   // não usado: a Task_DeadMan espera o semáforo

void sistema_registrar_tarefas(TaskHandle_t rotfisio, TaskHandle_t *todas, int n) {
  h_rotfisio = rotfisio;
  h_tarefas = todas;
  n_tarefas = n;
}

#else
// ---- Versão sequencial: tudo roda no mesmo laço, não há concorrência ----
static float mb_pos = 0, mb_ref = 0, mb_forca = 0;
static bool mb_pos_ok = false, mb_ref_ok = false, mb_forca_ok = false;
static Evento buf_eventos[32];
static uint8_t ev_ini = 0, ev_n = 0;
static bool g_pedido_inicio = false;
static volatile bool g_emerg_pendente = false;

static void mb_criar() {}
static inline void pos_escrever(float v) { mb_pos = v; mb_pos_ok = true; }
static inline bool pos_ler(float &v) { v = mb_pos; return mb_pos_ok; }
static inline void ref_escrever(float v) { mb_ref = v; mb_ref_ok = true; }
static inline bool ref_ler(float &v) { v = mb_ref; return mb_ref_ok; }
static inline void forca_escrever(float v) { mb_forca = v; mb_forca_ok = true; }
static inline bool forca_ler(float &v) { v = mb_forca; return mb_forca_ok; }
static inline bool cfg_travar(uint32_t) { return true; }
static inline void cfg_liberar() {}
static inline bool serial_travar() { return true; }
static inline void serial_liberar() {}

static void enviar_evento(CodEvento cod, float valor = 0.0f) {
  if (ev_n >= 32) { g_eventos_perdidos++; return; }
  buf_eventos[(ev_ini + ev_n) % 32] = {(uint32_t)millis(), cod, valor};
  ev_n++;
}
static bool receber_evento(Evento &ev) {
  if (ev_n == 0) return false;
  ev = buf_eventos[ev_ini];
  ev_ini = (ev_ini + 1) % 32;
  ev_n--;
  return true;
}
static inline void sinalizar_inicio_rotina() { g_pedido_inicio = true; }
bool consumir_pedido_inicio() { bool p = g_pedido_inicio; g_pedido_inicio = false; return p; }
static inline void avisar_emergencia() { g_emerg_pendente = true; }
bool emergencia_pendente() { bool p = g_emerg_pendente; g_emerg_pendente = false; return p; }
#endif

// ============================================================================
//  Funções auxiliares
// ============================================================================
__attribute__((unused)) static float map_float(float x, float de_min, float de_max, float para_min, float para_max) {
  return (x - de_min) * (para_max - para_min) / (de_max - de_min) + para_min;
}

static inline Estado estado_atual() { return g_estado; }

// Troca de estado atômica: só troca se o estado atual for 'esperado'
static bool trocar_estado_se(Estado esperado, Estado novo) {
  bool ok;
  portENTER_CRITICAL(&mux_estado);
  ok = (g_estado == esperado);
  if (ok) g_estado = novo;
  portEXIT_CRITICAL(&mux_estado);
  return ok;
}

// Corte do motor por hardware: desliga os dois pinos do LEDC (matriz de GPIO,
// função da ROM) e força nível baixo no registrador. Leva ~1 us e pode ser
// chamada de dentro da ISR. Como R_EN/L_EN estão fixos em 5 V, PWM baixo nos
// dois lados = ponte H sem acionamento.
static void IRAM_ATTR cortar_pwm_hw() {
  GPIO_BAIXO(PIN_RPWM);
  GPIO_BAIXO(PIN_LPWM);
  gpio_matrix_out(PIN_RPWM, SIG_GPIO_OUT_IDX, false, false);
  gpio_matrix_out(PIN_LPWM, SIG_GPIO_OUT_IDX, false, false);
  g_pwm_cortado = true;
}

// Religa os pinos ao LEDC com duty 0 (só no RESET, fora da emergência)
static void religar_pwm() {
  ledcWrite(CANAL_RPWM, 0);
  ledcWrite(CANAL_LPWM, 0);
  ledcAttachPin(PIN_RPWM, CANAL_RPWM);
  ledcAttachPin(PIN_LPWM, CANAL_LPWM);
  g_pwm_cortado = false;
}

// Única função que escreve no motor. Dentro da seção crítica, a ISR de
// emergência não consegue interromper entre "verificar estado" e "escrever PWM".
static int aplicar_saida(int pwm) {
  portENTER_CRITICAL(&mux_estado);
  bool liberado = (g_estado == EXECUTANDO) && !g_pwm_cortado;
  if (!liberado) pwm = 0;
#if MODO_SIMULACAO
  // Simulação: o PWM só alimenta a planta simulada; a ponte H real fica parada
  ledcWrite(CANAL_RPWM, 0);
  ledcWrite(CANAL_LPWM, 0);
#else
  ledcWrite(CANAL_RPWM, pwm > 0 ? pwm : 0);
  ledcWrite(CANAL_LPWM, pwm < 0 ? -pwm : 0);
#endif
  g_pwm = pwm;
  portEXIT_CRITICAL(&mux_estado);
  return pwm;
}

// Entrada em emergência chamada por tarefas / pelo laço
static void entrar_emergencia(CodEvento motivo, float valor = 0) {
  bool nova = false;
  portENTER_CRITICAL(&mux_estado);
  if (g_estado != EMERGENCIA) {
    nova = true;
    g_estado = EMERGENCIA;
    cortar_pwm_hw();
    g_t_corte_us = agora_us32();
    g_valor_emerg = valor;
    g_motivo_emerg = motivo;
  }
  portEXIT_CRITICAL(&mux_estado);
  if (nova) avisar_emergencia();   // só avisa na ENTRADA da emergência
}

static bool deadman_pressionado() {
#if USAR_DEADMAN
  return digitalRead(PIN_BOT_DEADMAN) == BOTAO_NIVEL_ATIVO;
#else
  return true;
#endif
}

// ============================================================================
//  Interrupções dos botões
// ============================================================================
#if !VERSAO_SEQUENCIAL
// Versão concorrente: a ISR CORTA o motor na hora e acorda a Task_DeadMan.
static void IRAM_ATTR emergencia_isr(CodEvento motivo, uint32_t t_borda) {
  BaseType_t acordou = pdFALSE;
  bool nova = false;
  portENTER_CRITICAL_ISR(&mux_estado);
  if (g_estado != EMERGENCIA) {
    nova = true;
    g_estado = EMERGENCIA;
    cortar_pwm_hw();
    g_t_corte_us = agora_us32();
    g_t_borda_us = t_borda;
    g_valor_emerg = 0;
    g_motivo_emerg = motivo;
  }
  portEXIT_CRITICAL_ISR(&mux_estado);
  // Repiques do botão ou novos apertos já em emergência não geram novo aviso
  if (nova) avisar_emergencia_isr(&acordou);
  if (acordou) portYIELD_FROM_ISR();
}

// Dead man's switch: soltar o botão com o motor podendo se mover
static void IRAM_ATTR isr_deadman() {
  uint32_t t = agora_us32();
  Estado e = g_estado;
  if (!BOT_PRESSIONADO_REG(PIN_BOT_DEADMAN) && (e == AGUARDANDO || e == EXECUTANDO)) {
    emergencia_isr(EV_EMERG_DEADMAN, t);
  }
}

// Botão de emergência: apertar
static void IRAM_ATTR isr_emergencia() {
  uint32_t t = agora_us32();
  if (BOT_PRESSIONADO_REG(PIN_BOT_EMERG)) emergencia_isr(EV_EMERG_BOTAO, t);
}

#else
// Versão sequencial: a ISR NÃO age, só marca o instante da borda (instrumentação).
// Quem detecta e corta o motor é a varredura do laço (verificar_botoes()).
// Assim o RT3 mede o atraso real da varredura, com o mesmo método da versão RTOS.
static void IRAM_ATTR isr_deadman() {
  uint32_t t = agora_us32();
  Estado e = g_estado;
  if (!BOT_PRESSIONADO_REG(PIN_BOT_DEADMAN) && (e == AGUARDANDO || e == EXECUTANDO) &&
      g_t_borda_us == 0) {
    g_t_borda_us = t;
  }
}
static void IRAM_ATTR isr_emergencia() {
  uint32_t t = agora_us32();
  if (BOT_PRESSIONADO_REG(PIN_BOT_EMERG) && g_estado != EMERGENCIA && g_t_borda_us == 0) {
    g_t_borda_us = t;
  }
}
#endif

// Borda de descida do DOUT do HX711 = "dado novo pronto" (instrumentação do RT1)
static void IRAM_ATTR isr_hx_dout() {
  if (!hx.lendo) hx.t_borda_dout_us = agora_us32();
}

void verificar_botoes() {
#if VERSAO_SEQUENCIAL
  uint32_t tb = g_t_borda_us;   // lida ANTES dos pinos (ver abaixo)
#endif
  Estado e = estado_atual();
#if USAR_DEADMAN
  if ((e == AGUARDANDO || e == EXECUTANDO) && !deadman_pressionado()) {
    entrar_emergencia(EV_EMERG_DEADMAN);
  }
#endif
  if (e != EMERGENCIA && digitalRead(PIN_BOT_EMERG) == BOTAO_NIVEL_ATIVO) {
    entrar_emergencia(EV_EMERG_BOTAO);
  }
#if VERSAO_SEQUENCIAL
  // A ISR viu uma borda perigosa, mas quando a varredura olhou os pinos o botão
  // já tinha voltado: o laço perdeu o evento (pulso mais curto que uma volta).
  if (tb != 0 && estado_atual() != EMERGENCIA) {
    g_botao_perdidos++;
    if (g_t_borda_us == tb) g_t_borda_us = 0;
  }
#endif
}

void processar_emergencia() {
  if (estado_atual() != EMERGENCIA) return;
  aplicar_saida(0);                 // zera também o duty do LEDC
  GPIO_ALTO(PIN_DBG_DEADMAN);
  uint32_t agora = agora_us32();
  CodEvento motivo = g_motivo_emerg;
  float valor = g_valor_emerg;
  uint32_t tc = g_t_corte_us;
  uint32_t tb = g_t_borda_us;
  g_t_borda_us = 0;
  enviar_evento(motivo, valor);
  // RT3 só é registrado quando a ISR marcou a borda. Se a emergência veio da
  // varredura sem borda registrada, o instante real da borda é desconhecido.
  if ((motivo == EV_EMERG_DEADMAN || motivo == EV_EMERG_BOTAO) && tb != 0) {
    uint32_t rt3 = tc - tb;
    lat_rt3.registrar(rt3);
    lat_rt3t.registrar(agora - tb);
    enviar_evento(EV_RT3, (float)rt3);
  }
}

// ============================================================================
//  Configuração persistente (flash / NVS)
// ============================================================================
static float ler_param(const char *chave, float padrao) {
  return prefs.isKey(chave) ? prefs.getFloat(chave, padrao) : padrao;
}

static void carregar_config() {
  prefs.begin("exo", false);   // false: cria o espaço na 1ª vez (evita erro NOT_FOUND)
  g_cfg.kp = ler_param("kp", KP_PADRAO);
  g_cfg.ki = ler_param("ki", KI_PADRAO);
  g_cfg.kd = ler_param("kd", KD_PADRAO);
  g_cfg.zm = ler_param("zm", ZM_PADRAO);
  // Chaves "cmin0"/"cmax0": calibração em 0° e 90° (montagem de 03/12/2026).
  // As chaves antigas "cmin"/"cmax" (calibração em 12°) são ignoradas de propósito.
  g_cfg.cal_min_mv = ler_param("cmin0", ADC_MIN_PADRAO_MV);
  g_cfg.cal_max_mv = ler_param("cmax0", ADC_MAX_PADRAO_MV);
  g_cfg.limiar_n = ler_param("lim", LIMIAR_FORCA_N);
  g_cfg.escala_hx = ler_param("esc", ESCALA_HX_PADRAO);
  g_cfg.pwm_lim = ler_param("plim", PWM_LIM_PADRAO);
  g_cfg.inverter = ler_param("inv", INVERTER_PADRAO);
  g_cfg.pwm_home = ler_param("phom", PWM_HOME_PADRAO);
  prefs.end();
}

static void salvar_config(const Config &c) {
  prefs.begin("exo", false);
  prefs.putFloat("kp", c.kp);
  prefs.putFloat("ki", c.ki);
  prefs.putFloat("kd", c.kd);
  prefs.putFloat("zm", c.zm);
  prefs.putFloat("cmin0", c.cal_min_mv);
  prefs.putFloat("cmax0", c.cal_max_mv);
  prefs.putFloat("lim", c.limiar_n);
  prefs.putFloat("esc", c.escala_hx);
  prefs.putFloat("plim", c.pwm_lim);
  prefs.putFloat("inv", c.inverter);
  prefs.putFloat("phom", c.pwm_home);
  prefs.end();
}

static void apagar_config() {
  prefs.begin("exo", false);
  prefs.clear();
  prefs.end();
}

static bool celula_respondendo() {
#if MODO_SIMULACAO
  return true;
#elif USAR_CELULA
  return g_t_ult_hx_ms != 0 && (millis() - g_t_ult_hx_ms) < HX_TIMEOUT_MS;
#else
  return false;
#endif
}

// ============================================================================
//  Funcionalidades
// ============================================================================

// ---- Planta simulada: motor DC + redução, integrada a cada 5 ms ----
#if MODO_SIMULACAO
static float sim_passo(float dt) {
  static float th = 10.0f, w = 0.0f;
  float pos_forcada = g_sim_pos_forcada;
  if (!isnan(pos_forcada)) {          // comando SIMPOS (teste de limite)
    th = pos_forcada;
    w = 0;
    g_sim_pos_forcada = NAN;
  }
  float u = (float)g_pwm / PWM_MAX;
  float ue = (fabsf(u) < SIM_ZONA_MORTA) ? 0.0f : u;
  w += (SIM_VEL_MAX_DPS * ue - w) / SIM_TAU_S * dt;
  th += w * dt;
  const float bat_min = ANG_LIM_MIN - 15.0f, bat_max = ANG_LIM_MAX + 15.0f;
  if (th < bat_min) { th = bat_min; w = 0; }
  if (th > bat_max) { th = bat_max; w = 0; }
  float ruido = SIM_RUIDO_GRAUS * ((float)random(-1000, 1001) / 1000.0f);
  return th + ruido;
}
#endif

// ---- LerSens (5 ms): posição da junta + proteções de faixa e de sensor ----
void job_lersens() {
  static float buf[N_MEDIA_POT] = {0};
  static int idx = 0;
  static bool cheio = false;
  static float mv_anterior = NAN;
  bool salto = false;
  float ang;

#if MODO_SIMULACAO
  (void)buf; (void)idx; (void)cheio; (void)mv_anterior;
  ang = sim_passo(T_LERSENS_MS / 1000.0f);
#else
  // analogReadMilliVolts usa a calibração de fábrica do ADC (mais linear)
  float mv_inst = (float)analogReadMilliVolts(PIN_POT);
  // Salto brusco entre duas leituras = cursor saiu da pista ou mau contato
  salto = !isnan(mv_anterior) && fabsf(mv_inst - mv_anterior) > SALTO_MAX_MV;
  mv_anterior = mv_inst;
  buf[idx] = mv_inst;
  idx = (idx + 1) % N_MEDIA_POT;
  if (idx == 0) cheio = true;
  int n = cheio ? N_MEDIA_POT : idx;
  float soma = 0;
  for (int i = 0; i < n; i++) soma += buf[i];
  float mv = soma / n;
  g_pot_mv = mv;
  g_pot_saturado = (mv >= POT_SAT_MV);
  g_pot_chao = (mv <= POT_SAT_MIN_MV);
  float cmin = g_cfg.cal_min_mv, cmax = g_cfg.cal_max_mv;  // floats: leitura atômica
  ang = map_float(mv, cmin, cmax, ANG_CAL_MIN, ANG_CAL_MAX);
#endif
  // Sem constrain: queremos ENXERGAR quando a junta passa do limite
  pos_escrever(ang);

  Estado e = estado_atual();
  if (e == AGUARDANDO || e == EXECUTANDO) {
    bool sat = g_pot_saturado;
    if (salto) {
      entrar_emergencia(EV_EMERG_SENSOR, g_pot_mv);
    } else if (g_pot_chao || (!sat && ang > ANG_PROT_MAX)) {
      // Acima do limite, ou leitura no chão do ADC (ângulo real desconhecido)
      entrar_emergencia(EV_EMERG_LIMITE, ang);
    } else if (!g_homing && (sat || ang < ANG_PROT_MIN)) {
      // Hiperextensão (abaixo de ANG_PROT_MIN) ou leitura saturada, em qualquer
      // fase da rotina -> emergência. Montagem de 03/12: 0° é medido, então não
      // há mais exceção para a subida inicial.
      entrar_emergencia(EV_EMERG_LIMITE, ang);
    }
  }
}

// ---- ExecPID (10 ms): controle de posição ----
void job_pid() {
  static const float dt = T_PID_MS / 1000.0f;
  static const float ALFA_D = 0.3f;    // filtro passa-baixa do termo derivativo
  static Config cfg = g_cfg;
  static float integral = 0, d_filt = 0, pos_ant = 0;
  static bool tem_pos_ant = false;
  static uint32_t ms_erro_grande = 0;  // tempo acumulado com erro de seguimento alto
  static bool dbg = false;

  dbg = !dbg;
  if (dbg) GPIO_ALTO(PIN_DBG_PID); else GPIO_BAIXO(PIN_DBG_PID);

  // Cópia local da configuração (não espera se o mutex estiver ocupado)
  if (cfg_travar(0)) {
    cfg = g_cfg;
    cfg_liberar();
  }

  float pos = 0, ref = 0;
  if (!pos_ler(pos)) {            // ainda sem leitura do sensor
    aplicar_saida(0);
    return;
  }
  if (!tem_pos_ant) { pos_ant = pos; tem_pos_ant = true; }
  if (!ref_ler(ref)) ref = pos;

  int pwm = 0;
  bool executando = (estado_atual() == EXECUTANDO);
  if (executando && g_homing) {
    // Saída da zona cega: PWM fixo no sentido da flexão (sem realimentação,
    // pois a leitura está saturada). Quem encerra é a RotFisio.
    float ph = cfg.pwm_home < cfg.pwm_lim ? cfg.pwm_home : cfg.pwm_lim;
    pwm = (int)lroundf(ph);
    integral = 0;
    d_filt = 0;
    ms_erro_grande = 0;
  } else if (executando) {
    float erro = ref - pos;

    // Erro de seguimento persistente -> algo errado (sensor, sentido, travamento)
    if (fabsf(erro) > ERRO_SEG_MAX_GRAUS) {
      ms_erro_grande += T_PID_MS;
      if (ms_erro_grande >= ERRO_SEG_TEMPO_MS) entrar_emergencia(EV_EMERG_SEGUIMENTO, erro);
    } else {
      ms_erro_grande = 0;
    }

    // Integral com anti-windup: limita o TERMO integral ao PWM máximo
    if (cfg.ki > 0) {
      integral += erro * dt;
      float I = cfg.ki * integral;
      if (I > cfg.pwm_lim) integral = cfg.pwm_lim / cfg.ki;
      if (I < -cfg.pwm_lim) integral = -cfg.pwm_lim / cfg.ki;
    } else {
      integral = 0;
    }

    // Derivada da MEDIDA (sem "chute" quando a referência muda), filtrada
    float d_med = -(pos - pos_ant) / dt;
    d_filt += ALFA_D * (d_med - d_filt);

    float u = cfg.kp * erro + cfg.ki * integral + cfg.kd * d_filt;

    // Compensação de zona morta (só com erro relevante, para não vibrar parado)
    if (fabsf(erro) > 0.5f && cfg.zm > 0) u += (u > 0) ? cfg.zm : -cfg.zm;

    if (u > cfg.pwm_lim) u = cfg.pwm_lim;
    if (u < -cfg.pwm_lim) u = -cfg.pwm_lim;
    pwm = (int)lroundf(u);
  } else {
    integral = 0;
    d_filt = 0;
    ms_erro_grande = 0;
  }
  pos_ant = pos;
  // Inversão de sentido por software (a telemetria mostra o PWM realmente aplicado)
  aplicar_saida((cfg.inverter != 0) ? -pwm : pwm);

  // RT1: primeira atuação após o gatilho (medido DEPOIS de escrever no LEDC)
  if (executando) {
    uint32_t tg = g_t_gatilho_us;
    if (tg != 0) {
      g_t_gatilho_us = 0;
      uint32_t lat = agora_us32() - tg;
      lat_rt1.registrar(lat);
      enviar_evento(EV_RT1, (float)lat);
    }
  }
}

// ---- RotFisio (20 ms): referência da rotina de fisioterapia ----
enum FaseRot { ESPERA, HOMING, APROXIMACAO, CICLOS };
static FaseRot s_fase = ESPERA;

bool rotfisio_esperando() { return s_fase == ESPERA; }

void job_rotfisio(bool pedido_inicio) {
  static uint32_t ms_homing = 0;
  static Rotina r = g_rotina;
  static float ref = 0, t = 0;
  const float dt = T_ROTFISIO_MS / 1000.0f;

  if (s_fase == ESPERA) {
    if (!pedido_inicio) return;
    if (cfg_travar(5)) {
      r = g_rotina;
      cfg_liberar();
    }
    // Na zona cega o homing é ligado ANTES de entrar em EXECUTANDO, para a
    // proteção de saturação da LerSens não disparar nesse intervalo.
    bool comecar_homing = g_pot_saturado;
    g_homing = comecar_homing;
    g_fase_inicial = true;
    if (!trocar_estado_se(AGUARDANDO, EXECUTANDO)) {  // pedido velho
      g_homing = false;
      g_fase_inicial = false;
      return;
    }
    pos_ler(ref);                     // parte da posição atual: sem degrau
    ref_escrever(ref);
    t = 0;
    g_rep = 0;
    ms_homing = 0;
    s_fase = comecar_homing ? HOMING : APROXIMACAO;
    enviar_evento(EV_ROTINA_INICIO);
    if (comecar_homing) enviar_evento(EV_HOMING_INICIO);
  }

  if (estado_atual() != EXECUTANDO) {
    // STOP ou emergência no meio da rotina
    g_homing = false;
    g_fase_inicial = false;
    s_fase = ESPERA;
    enviar_evento(EV_ROTINA_ABORT, g_rep);
    return;
  }

  if (s_fase == HOMING) {
    pos_ler(ref);                     // referência acompanha a medida
    if (!g_pot_saturado) {
      // Saiu da zona cega: a partir daqui o PID assume, sem degrau
      g_homing = false;
      s_fase = APROXIMACAO;
      enviar_evento(EV_HOMING_FIM, ref);
    } else {
      ms_homing += T_ROTFISIO_MS;
      if (ms_homing >= HOMING_TIMEOUT_MS) entrar_emergencia(EV_EMERG_HOMING, ref);
    }
  } else if (s_fase == APROXIMACAO) {
    // Rampa até o ângulo inicial com velocidade limitada
    // A rampa acompanha o limite de velocidade escolhido (VELMAX)
    float passo = VEL_APROX_DPS * (g_vel_max / VEL_MAX_ROTINA_DPS) * dt;
    float falta = r.ang_min - ref;
    if (fabsf(falta) <= passo) {
      ref = r.ang_min;
      s_fase = CICLOS;
      t = 0;
      g_fase_inicial = false;   // a partir daqui vale o limite inferior
    } else {
      ref += (falta > 0) ? passo : -passo;
    }
  } else {  // CICLOS: cosseno começa e termina com velocidade zero
    t += dt;
    float fase_rad = 2.0f * PI * t / r.periodo_s;
    ref = r.ang_min + (r.ang_max - r.ang_min) * 0.5f * (1.0f - cosf(fase_rad));
    uint16_t rep = (uint16_t)(t / r.periodo_s);
    if (rep != g_rep) {
      g_rep = rep;
      enviar_evento(EV_ROTINA_REP, rep);
    }
    if (t >= r.reps * r.periodo_s) {
      ref = r.ang_min;
      ref_escrever(ref);
      trocar_estado_se(EXECUTANDO, PARADO);
      g_fase_inicial = false;
      enviar_evento(EV_ROTINA_FIM, r.reps);
      s_fase = ESPERA;
      return;
    }
  }
  ref_escrever(ref);
}

// ---- LerCell (12 ms): força na célula de carga + gatilho ----
void job_lercell() {
  static float forca = 0;
  static int32_t tara = 0;
  static int64_t soma = 0;
  static int n_med = 0;
  bool amostra_nova = false;
  uint32_t t_amostra = 0;

#if MODO_SIMULACAO
  forca = g_forca_sim;
  amostra_nova = true;
  t_amostra = agora_us32();
  if (g_pedido_tara) {
    g_pedido_tara = false;
    g_tara_ok = true;
    enviar_evento(EV_TARA_OK, 0);
  }
#elif !USAR_CELULA
  forca = 0.0f;                      // célula desativada
  g_pedido_tara = false;
#else
  if (hx.pronto()) {                 // não bloqueia se não houver dado novo
    uint32_t tb = hx.t_borda_dout_us;
    hx.t_borda_dout_us = 0;
    int32_t bruto = hx.ler();
    uint32_t agora = agora_us32();
    // Borda não registrada (1ª amostra) ou antiga demais -> usa o instante da leitura
    t_amostra = (tb != 0 && (agora - tb) < 50000) ? tb : agora;
    amostra_nova = true;
    g_hx_bruto = bruto;
    g_t_ult_hx_ms = millis();
    g_celula_falha_avisada = false;

    if (g_pedido_tara) {             // média de 10 leituras para a tara
      soma += bruto;
      if (++n_med >= 10) {
        tara = (int32_t)(soma / n_med);
        soma = 0;
        n_med = 0;
        g_pedido_tara = false;
        g_tara_ok = true;
        enviar_evento(EV_TARA_OK, (float)tara);
      }
    } else if (g_pedido_calforca_n > 0) {   // média de 10 leituras com o peso conhecido
      soma += (bruto - tara);
      if (++n_med >= 10) {
        float esc = (float)soma / n_med / g_pedido_calforca_n;
        soma = 0;
        n_med = 0;
        g_pedido_calforca_n = 0;
        if (cfg_travar(20)) {
          g_cfg.escala_hx = esc;
          cfg_liberar();
        }
        enviar_evento(EV_CALFORCA_OK, esc);
      }
    }
    float esc = g_cfg.escala_hx;
    forca = (esc != 0) ? (float)(bruto - tara) / esc : 0.0f;
  } else if (!celula_respondendo() && g_t_ult_hx_ms != 0 && !g_celula_falha_avisada) {
    g_celula_falha_avisada = true;
    enviar_evento(EV_CELULA_FALHA);
    if (estado_atual() == AGUARDANDO && g_rotina.gatilho) {
      trocar_estado_se(AGUARDANDO, PARADO);   // não fica esperando um gatilho que não vem
      enviar_evento(EV_ROTINA_ABORT, 0);
    }
  }
#endif
  (void)tara; (void)soma; (void)n_med;
  forca_escrever(forca);

  // Gatilho: paciente começou a fazer força (só com amostra nova e rotina com gatilho)
  if (amostra_nova && g_rotina.gatilho && estado_atual() == AGUARDANDO &&
      fabsf(forca) >= g_cfg.limiar_n) {
    if (g_t_gatilho_us == 0) {
      g_t_gatilho_us = t_amostra;
      enviar_evento(EV_GATILHO, forca);
    }
    sinalizar_inicio_rotina();
  }
}

// ============================================================================
//  Comunicação (protocolo serial)
// ============================================================================
// Envia uma linha pelo Bluetooth sem arriscar travar a comunicação.
// A biblioteca espera até 1 s quando a fila de envio dela está cheia (sinal
// fraco ou PC lento). Depois de uma falha, o Bluetooth fica 2 s sem tentar,
// então essa espera acontece no máximo uma vez a cada 2 s.
#if USAR_BLUETOOTH
static void bt_escrever(const char *buf, size_t n) {
  if (!SerialBT.hasClient()) return;          // sem cliente: retorna na hora
  if (g_bt_em_pausa) {
    if (millis() - g_bt_t_falha_ms < 2000) { g_bt_falhas++; return; }
    g_bt_em_pausa = false;
  }
  if (SerialBT.write((const uint8_t *)buf, n) == n) {
    g_bt_linhas++;
  } else {
    g_bt_falhas++;
    g_bt_em_pausa = true;
    g_bt_t_falha_ms = millis();
  }
}
#endif

static void serial_printf(const char *fmt, ...) {
  char buf[200];
  va_list args;
  va_start(args, fmt);
  int n = vsnprintf(buf, sizeof(buf), fmt, args);
  va_end(args);
  if (n < 0) return;
  size_t len = (size_t)n < sizeof(buf) ? (size_t)n : sizeof(buf) - 1;
  if (serial_travar()) {
    Serial.write((const uint8_t *)buf, len);   // canal 1: cabo USB
#if USAR_BLUETOOTH
    bt_escrever(buf, len);                     // canal 2: Bluetooth
#endif
    serial_liberar();
  } else {
    g_linhas_descartadas++;
  }
}

// Cópias usadas para imprimir (evita imprimir números de ativações diferentes)
static EstatTarefa copia_est;

static void imprimir_estat(const EstatTarefa &orig) {
  copia_est = orig;
  const EstatTarefa &e = copia_est;
  uint32_t n = e.n, ne = e.n_exec;
  // S,nome,n,T_us,per_med,per_min,per_max,jit_max,jit_p99,exec_med,exec_max,D_us,
  //   dl_perdidos,atrasos,resp_med,resp_max,atraso_ini_max
  serial_printf("S,%s,%u,%u,%.1f,%u,%u,%u,%u,%.1f,%u,%u,%u,%u,%.1f,%u,%u\n",
                e.nome, (unsigned)n, (unsigned)e.periodo_us,
                n ? (double)e.periodo_soma / n : 0.0,
                (unsigned)(n ? e.periodo_min : 0), (unsigned)e.periodo_max,
                (unsigned)e.jitter_max, (unsigned)e.jitter_p99(),
                ne ? (double)e.exec_soma / ne : 0.0, (unsigned)e.exec_max,
                (unsigned)e.deadline_us, (unsigned)e.deadlines_perdidos,
                (unsigned)e.atrasos,
                ne ? (double)e.resp_soma / ne : 0.0, (unsigned)e.resp_max,
                (unsigned)e.atraso_inicio_max);
}

static void imprimir_lat(const char *nome, const MedLatencia &m) {
  uint32_t n = m.n;
  serial_printf("S,%s,%u,%u,%.1f,%u,%u\n", nome, (unsigned)n, (unsigned)m.ultimo,
                n ? (double)m.soma / n : 0.0, (unsigned)m.maximo,
                (unsigned)(n ? m.minimo : 0));
}

static void imprimir_cfg() {
  Config c;
  Rotina r;
  cfg_travar(UINT32_MAX);
  c = g_cfg;
  r = g_rotina;
  cfg_liberar();
  serial_printf("I,CFG,kp=%.3f,ki=%.3f,kd=%.3f,zm=%.1f,cal_min_mv=%.0f,cal_max_mv=%.0f,"
                "limiar_n=%.2f,escala_hx=%.3f,pwm_lim=%.0f,pwm_home=%.0f,inverter=%d,vel_max=%.1f\n",
                c.kp, c.ki, c.kd, c.zm, c.cal_min_mv, c.cal_max_mv, c.limiar_n,
                c.escala_hx, c.pwm_lim, c.pwm_home, c.inverter != 0 ? 1 : 0, (double)g_vel_max);
  serial_printf("I,MODO,exec=%s,nucleo_comunic=%d,sim=%d,deadman=%d,celula=%d,"
                "tara_ok=%d,celula_ok=%d,carga_us=%u,bt=%d\n",
                NOME_VERSAO, VERSAO_SEQUENCIAL ? 1 : NUCLEO_COMUNIC, MODO_SIMULACAO,
                USAR_DEADMAN, USAR_CELULA, g_tara_ok ? 1 : 0, celula_respondendo() ? 1 : 0,
                (unsigned)g_carga_us, USAR_BLUETOOTH);
  serial_printf("I,ROTINA,ang_min=%.1f,ang_max=%.1f,periodo_s=%.2f,reps=%u,gatilho=%d\n",
                r.ang_min, r.ang_max, r.periodo_s, r.reps, r.gatilho ? 1 : 0);
}

static void imprimir_stats() {
  imprimir_estat(est_lersens);
  imprimir_estat(est_pid);
  imprimir_estat(est_rotfisio);
  imprimir_estat(est_lercell);
  imprimir_estat(est_comunic);
  imprimir_lat("RT1", lat_rt1);
  imprimir_lat("RT3", lat_rt3);
  imprimir_lat("RT3T", lat_rt3t);
  // Ocupação: soma dos tempos de execução / tempo desde o ZERAR
  int64_t janela = esp_timer_get_time() - g_t_zerar_us;
  double ctrl = (double)(est_lersens.exec_soma + est_pid.exec_soma +
                         est_rotfisio.exec_soma + est_lercell.exec_soma);
  double com = (double)est_comunic.exec_soma;
  serial_printf("S,CPU,%lld,%.2f,%.2f\n", (long long)janela,
                janela > 0 ? 100.0 * ctrl / janela : 0.0,
                janela > 0 ? 100.0 * com / janela : 0.0);
  serial_printf("S,COM,%u,%u,%u,%u,%u,%u,%u\n", (unsigned)g_eventos_perdidos,
                (unsigned)g_linhas_descartadas, (unsigned)g_botao_perdidos,
                (unsigned)g_telem_enviadas, (unsigned)g_cmds_recebidos,
                (unsigned)g_linhas_longas, (unsigned)g_carga_us);
#if USAR_BLUETOOTH
  // S,BT,cliente_conectado,linhas_enviadas,falhas_envio,comandos_recebidos
  serial_printf("S,BT,%d,%u,%u,%u\n", SerialBT.hasClient() ? 1 : 0, (unsigned)g_bt_linhas,
                (unsigned)g_bt_falhas, (unsigned)g_bt_cmds);
#endif
#if !VERSAO_SEQUENCIAL
  for (int i = 0; i < n_tarefas; i++) {
    if (h_tarefas[i]) {
      serial_printf("S,STACK,%s,%u\n", pcTaskGetName(h_tarefas[i]),
                    (unsigned)uxTaskGetStackHighWaterMark(h_tarefas[i]));
    }
  }
#endif
}

static void zerar_medicoes() {
  est_lersens.pedido_zerar = true;
  est_pid.pedido_zerar = true;
  est_rotfisio.pedido_zerar = true;
  est_lercell.pedido_zerar = true;
  est_comunic.pedido_zerar = true;
  lat_rt1.zerar();
  lat_rt3.zerar();
  lat_rt3t.zerar();
  g_eventos_perdidos = 0;
  g_linhas_descartadas = 0;
  g_botao_perdidos = 0;
  g_telem_enviadas = 0;
  g_cmds_recebidos = 0;
  g_linhas_longas = 0;
#if USAR_BLUETOOTH
  g_bt_linhas = 0;
  g_bt_falhas = 0;
  g_bt_cmds = 0;
#endif
  g_t_zerar_us = esp_timer_get_time();
}

static void ack(const char *cmd) { serial_printf("A,%s\n", cmd); }
static void nack(const char *cmd, const char *motivo) { serial_printf("N,%s,%s\n", cmd, motivo); }

// Divide "CMD,a,b,c" em campos; devolve o número de campos
static int separar(char *linha, char *campos[], int max) {
  int n = 0;
  char *p = strtok(linha, ",");
  while (p && n < max) {
    campos[n++] = p;
    p = strtok(NULL, ",");
  }
  return n;
}

static bool para_float(const char *s, float &v) {
  char *fim;
  v = strtof(s, &fim);
  return fim != s && *fim == '\0' && isfinite(v);
}

static void processar_comando(char *linha) {
  char *c[8];
  int n = separar(linha, c, 8);
  if (n == 0) return;
  g_cmds_recebidos++;
  for (char *p = c[0]; *p; p++) *p = toupper((unsigned char)*p);
  const char *cmd = c[0];
  float v[7] = {0};
  for (int i = 1; i < n; i++) {
    if (!para_float(c[i], v[i - 1])) { nack(cmd, "argumento_invalido"); return; }
  }

  if (!strcmp(cmd, "PING")) {
    ack(cmd);

  } else if (!strcmp(cmd, "START")) {
    // START,ang_min,ang_max,periodo_s,reps,gatilho
    if (n != 6) { nack(cmd, "uso:START,ang_min,ang_max,periodo_s,reps,gatilho"); return; }
    Rotina r = {v[0], v[1], v[2], (uint16_t)v[3], v[4] != 0};
    if (r.ang_min < ANG_LIM_MIN || r.ang_max > ANG_LIM_MAX || r.ang_min >= r.ang_max) {
      nack(cmd, "angulos_fora_do_limite"); return;
    }
    if (r.periodo_s < 1.0f || r.periodo_s > PERIODO_MAX_S) { nack(cmd, "periodo_invalido"); return; }
    if (v[3] < 1 || v[3] > 200) { nack(cmd, "reps_invalido"); return; }
    // velocidade de pico da senoide = pi*(amax-amin)/T
    float vel_pico = PI * (r.ang_max - r.ang_min) / r.periodo_s;
    if (vel_pico > g_vel_max) { nack(cmd, "rotina_rapida_demais"); return; }
    if (r.gatilho) {
#if !USAR_CELULA && !MODO_SIMULACAO
      nack(cmd, "celula_desativada_use_gatilho_0"); return;
#else
      if (!g_tara_ok) { nack(cmd, "faca_TARA_antes"); return; }
  #if !MODO_SIMULACAO
      if (g_cfg.escala_hx == ESCALA_HX_PADRAO) { nack(cmd, "calibre_a_escala_CALFORCA_ou_ESCALA"); return; }
      if (!celula_respondendo()) { nack(cmd, "celula_sem_resposta"); return; }
  #endif
      float f = 0;
      forca_ler(f);
      if (fabsf(f) >= g_cfg.limiar_n) { nack(cmd, "forca_ja_acima_do_limiar"); return; }
#endif
    }
    if (!deadman_pressionado()) { nack(cmd, "deadman_solto"); return; }
    float pos_atual = 0;
    pos_ler(pos_atual);
    // A junta precisa estar dentro da faixa medida: nem acima do limite, nem
    // hiperestendida (abaixo de ANG_PROT_MIN ou com a leitura saturada).
    if (g_pot_chao) {
      nack(cmd, "leitura_do_pot_no_minimo_reengrenar_e_recalibrar"); return;
    }
    if (g_pot_saturado || pos_atual < ANG_PROT_MIN) {
      nack(cmd, "junta_hiperestendida"); return;
    }
    if (pos_atual > ANG_PROT_MAX) {
      nack(cmd, "junta_fora_da_faixa_de_operacao"); return;
    }

    cfg_travar(UINT32_MAX);
    g_rotina = r;
    cfg_liberar();
    g_t_gatilho_us = 0;
    if (!trocar_estado_se(PARADO, AGUARDANDO)) { nack(cmd, "estado"); return; }
    if (!r.gatilho) sinalizar_inicio_rotina();
    ack(cmd);

  } else if (!strcmp(cmd, "STOP")) {
    if (trocar_estado_se(EXECUTANDO, PARADO) || trocar_estado_se(AGUARDANDO, PARADO)) ack(cmd);
    else nack(cmd, "estado");

  } else if (!strcmp(cmd, "RESET")) {
    if (estado_atual() != EMERGENCIA) { nack(cmd, "estado"); return; }
    religar_pwm();                     // duty 0: o motor continua parado
    if (trocar_estado_se(EMERGENCIA, PARADO)) {
      GPIO_BAIXO(PIN_DBG_DEADMAN);
      enviar_evento(EV_RESET);
      ack(cmd);
    } else {
      nack(cmd, "estado");
    }

  } else if (!strcmp(cmd, "PID")) {
    // PID,kp,ki,kd[,zm]
    if (n != 4 && n != 5) { nack(cmd, "uso:PID,kp,ki,kd[,zm]"); return; }
    if (v[0] < 0 || v[1] < 0 || v[2] < 0 || (n == 5 && v[3] < 0)) { nack(cmd, "ganho_negativo"); return; }
    cfg_travar(UINT32_MAX);
    g_cfg.kp = v[0]; g_cfg.ki = v[1]; g_cfg.kd = v[2];
    if (n == 5) g_cfg.zm = v[3];
    cfg_liberar();
    ack(cmd);

  } else if (!strcmp(cmd, "LIMPWM")) {
    if (n != 2 || v[0] < 0 || v[0] > PWM_MAX) { nack(cmd, "uso:LIMPWM,0a1023"); return; }
    cfg_travar(UINT32_MAX);
    g_cfg.pwm_lim = v[0];
    cfg_liberar();
    ack(cmd);

  } else if (!strcmp(cmd, "HOMEPWM")) {
    if (n != 2 || v[0] < 0 || v[0] > PWM_MAX) { nack(cmd, "uso:HOMEPWM,0a1023"); return; }
    cfg_travar(UINT32_MAX);
    g_cfg.pwm_home = v[0];
    cfg_liberar();
    ack(cmd);

  } else if (!strcmp(cmd, "INVERTER")) {
    if (n != 2) { nack(cmd, "uso:INVERTER,0|1"); return; }
    if (estado_atual() == EXECUTANDO) { nack(cmd, "estado"); return; }
    cfg_travar(UINT32_MAX);
    g_cfg.inverter = (v[0] != 0) ? 1.0f : 0.0f;
    cfg_liberar();
    ack(cmd);

  } else if (!strcmp(cmd, "VELMAX")) {
    // VELMAX,graus_por_s: pico de velocidade aceito nas rotinas (não é salvo)
    if (n != 2 || v[0] < 1.0f || v[0] > VEL_MAX_ABS_DPS) { nack(cmd, "uso:VELMAX,1a30"); return; }
    if (estado_atual() == EXECUTANDO || estado_atual() == AGUARDANDO) { nack(cmd, "estado"); return; }
    g_vel_max = v[0];
    serial_printf("A,VELMAX,%.1f\n", (double)g_vel_max);

  } else if (!strcmp(cmd, "LIMIAR")) {
    if (n != 2 || v[0] <= 0) { nack(cmd, "uso:LIMIAR,newtons"); return; }
    cfg_travar(UINT32_MAX);
    g_cfg.limiar_n = v[0];
    cfg_liberar();
    ack(cmd);

  } else if (!strcmp(cmd, "ESCALA")) {
    if (n != 2 || v[0] == 0) { nack(cmd, "uso:ESCALA,contagens_por_newton"); return; }
    cfg_travar(UINT32_MAX);
    g_cfg.escala_hx = v[0];
    cfg_liberar();
    ack(cmd);

  } else if (!strcmp(cmd, "TARA")) {
#if !USAR_CELULA && !MODO_SIMULACAO
    nack(cmd, "celula_desativada");
#else
    if (estado_atual() == EXECUTANDO || estado_atual() == AGUARDANDO) { nack(cmd, "estado"); return; }
    if (!celula_respondendo()) { nack(cmd, "celula_sem_resposta"); return; }
    g_pedido_calforca_n = 0;
    g_pedido_tara = true;
    ack(cmd);   // o fim da tara chega como evento TARA_OK (~1 s a 10 Hz)
#endif

  } else if (!strcmp(cmd, "CALFORCA")) {
    // CALFORCA,newtons: com o peso conhecido apoiado na célula (depois da TARA)
#if !USAR_CELULA || MODO_SIMULACAO
    nack(cmd, "indisponivel");
#else
    if (n != 2 || v[0] <= 0) { nack(cmd, "uso:CALFORCA,newtons"); return; }
    if (estado_atual() == EXECUTANDO || estado_atual() == AGUARDANDO) { nack(cmd, "estado"); return; }
    if (!g_tara_ok) { nack(cmd, "faca_TARA_antes"); return; }
    if (!celula_respondendo()) { nack(cmd, "celula_sem_resposta"); return; }
    if (g_pedido_tara) { nack(cmd, "tara_em_andamento"); return; }
    g_pedido_calforca_n = v[0];
    ack(cmd);   // o resultado chega como evento CALFORCA_OK (valor = contagens/N)
#endif

  } else if (!strcmp(cmd, "CALMIN") || !strcmp(cmd, "CALMAX")) {
#if MODO_SIMULACAO
    nack(cmd, "indisponivel_na_simulacao");
#else
    if (estado_atual() == EXECUTANDO) { nack(cmd, "estado"); return; }
    float mv = g_pot_mv;
    cfg_travar(UINT32_MAX);
    if (cmd[3] == 'M' && cmd[4] == 'I') g_cfg.cal_min_mv = mv; else g_cfg.cal_max_mv = mv;
    cfg_liberar();
    serial_printf("A,%s,%.0f\n", cmd, mv);
#endif

  } else if (!strcmp(cmd, "SALVAR")) {
    // Gravar na flash pausa os dois núcleos por alguns ms: não fazer com o motor ativo
    if (estado_atual() == EXECUTANDO || estado_atual() == AGUARDANDO) { nack(cmd, "estado"); return; }
    Config c;
    cfg_travar(UINT32_MAX);
    c = g_cfg;
    cfg_liberar();
    salvar_config(c);
    ack(cmd);

  } else if (!strcmp(cmd, "PADRAO")) {
    if (estado_atual() == EXECUTANDO || estado_atual() == AGUARDANDO) { nack(cmd, "estado"); return; }
    apagar_config();
    cfg_travar(UINT32_MAX);
    carregar_config();
    cfg_liberar();
    ack(cmd);

  } else if (!strcmp(cmd, "CFG")) {
    imprimir_cfg();
    ack(cmd);

  } else if (!strcmp(cmd, "TELEM")) {
    if (n != 2) { nack(cmd, "uso:TELEM,0|1"); return; }
    g_telemetria = (v[0] != 0);
    ack(cmd);

  } else if (!strcmp(cmd, "CARGA")) {
    // CARGA,us: espera ocupada dentro da comunicação a cada 20 ms (ensaio sob carga)
    if (n != 2 || v[0] < 0 || v[0] > CARGA_MAX_US) { nack(cmd, "uso:CARGA,0a15000"); return; }
    g_carga_us = (uint32_t)v[0];
    ack(cmd);

  } else if (!strcmp(cmd, "STATS")) {
#if VERSAO_SEQUENCIAL
    // ~1,5 kB pela UART = ~130 ms com o laço parado (sem PID e sem dead man).
    // Na versão RTOS isso não acontece: só a Task_Comunic espera a UART.
    if (estado_atual() == EXECUTANDO || estado_atual() == AGUARDANDO) {
      nack(cmd, "superloop_pare_a_rotina_antes"); return;
    }
#endif
    imprimir_stats();
    ack(cmd);

  } else if (!strcmp(cmd, "ZERAR")) {
    zerar_medicoes();
    ack(cmd);

#if MODO_SIMULACAO
  } else if (!strcmp(cmd, "FORCA")) {
    if (n != 2) { nack(cmd, "uso:FORCA,newtons"); return; }
    g_forca_sim = v[0];
    ack(cmd);

  } else if (!strcmp(cmd, "SIMPOS")) {
    if (n != 2) { nack(cmd, "uso:SIMPOS,graus"); return; }
    g_sim_pos_forcada = v[0];
    ack(cmd);
#endif

  } else {
    nack(cmd, "comando_desconhecido");
  }
}

// Montagem de linhas recebidas: um buffer por canal (USB e Bluetooth), para
// que bytes chegando pelos dois ao mesmo tempo não se misturem.
struct LeitorLinha {
  char linha[128];
  size_t len = 0;
  bool descartando = false;
};

// Lê o que chegou no canal e executa cada linha completa. Devolve o nº de comandos.
static uint32_t ler_canal(Stream &canal, LeitorLinha &l) {
  uint32_t n_cmds = 0;
  int limite = 256;   // no máximo 256 bytes por ativação (não monopoliza a função)
  while (limite-- > 0 && canal.available()) {
    char ch = (char)canal.read();
    if (ch == '\r') continue;
    if (ch == '\n') {
      l.linha[l.len] = '\0';
      if (!l.descartando && l.len > 0) {
        processar_comando(l.linha);
        n_cmds++;
      }
      l.len = 0;
      l.descartando = false;
    } else if (l.len < sizeof(l.linha) - 1) {
      l.linha[l.len++] = ch;
    } else {
      if (!l.descartando) g_linhas_longas++;
      l.descartando = true;   // linha longa demais: ignora até o próximo \n
    }
  }
  return n_cmds;
}

// ---- Comunic (20 ms): comandos, eventos, telemetria ----
void job_comunic() {
  static LeitorLinha leitor_usb;

  // 1) Comandos recebidos (linhas terminadas em \n), de cada canal
  ler_canal(Serial, leitor_usb);
#if USAR_BLUETOOTH
  static LeitorLinha leitor_bt;
  g_bt_cmds += ler_canal(SerialBT, leitor_bt);

  // Conexão / desconexão do Bluetooth viram eventos
  bool cliente = SerialBT.hasClient();
  if (cliente != g_bt_cliente) {
    g_bt_cliente = cliente;
    g_bt_em_pausa = false;
    enviar_evento(cliente ? EV_BT_CONECTADO : EV_BT_DESCONECTADO);
  }
#endif

  // 2) Eventos gerados pelas outras funcionalidades
  Evento ev;
  while (receber_evento(ev)) {
    serial_printf("E,%lu,%s,%.1f\n", (unsigned long)ev.t_ms, NOME_EVENTO[ev.cod], ev.valor);
  }

  // 3) Telemetria periódica
  if (g_telemetria) {
    float pos = 0, ref = 0, forca = 0;
    pos_ler(pos);
    ref_ler(ref);
    forca_ler(forca);
    // T,t_ms,estado,ang,ref,forca,pwm,rep,pot_mv
    serial_printf("T,%lu,%s,%.2f,%.2f,%.2f,%d,%u,%.0f\n", (unsigned long)millis(),
                  NOME_ESTADO[estado_atual()], pos, ref, forca, (int)g_pwm, (unsigned)g_rep,
                  (double)g_pot_mv);
    g_telem_enviadas++;
  }

  // 4) Carga artificial (ensaio "comportamento sob carga")
  uint32_t carga = g_carga_us;
  if (carga) {
    int64_t t0 = esp_timer_get_time();
    while (esp_timer_get_time() - t0 < carga) { }
  }
}

// ============================================================================
//  Inicialização
// ============================================================================
void sistema_iniciar() {
  // Motor desligado antes de qualquer outra coisa
  pinMode(PIN_RPWM, OUTPUT);
  pinMode(PIN_LPWM, OUTPUT);
  digitalWrite(PIN_RPWM, LOW);
  digitalWrite(PIN_LPWM, LOW);
  pinMode(PIN_DBG_PID, OUTPUT);
  pinMode(PIN_DBG_DEADMAN, OUTPUT);
  digitalWrite(PIN_DBG_PID, LOW);
  digitalWrite(PIN_DBG_DEADMAN, LOW);

  ledcSetup(CANAL_RPWM, PWM_FREQ, PWM_RES);
  ledcSetup(CANAL_LPWM, PWM_FREQ, PWM_RES);
  ledcAttachPin(PIN_RPWM, CANAL_RPWM);
  ledcAttachPin(PIN_LPWM, CANAL_LPWM);
  ledcWrite(CANAL_RPWM, 0);
  ledcWrite(CANAL_LPWM, 0);

  Serial.begin(115200);
  delay(200);
#if USAR_BLUETOOTH
  // Inicia o Bluetooth clássico (SPP). A pilha do Bluetooth roda no núcleo 0.
  if (!SerialBT.begin(NOME_BLUETOOTH)) {
    Serial.println("I,BT,falha_ao_iniciar");
  }
#endif

  // Botões: "VCC" vindo de GPIO e sinal com pull-down (solto = 0)
  pinMode(PIN_BOT_DEADMAN_ALIM, OUTPUT);
  pinMode(PIN_BOT_EMERG_ALIM, OUTPUT);
  digitalWrite(PIN_BOT_DEADMAN_ALIM, HIGH);
  digitalWrite(PIN_BOT_EMERG_ALIM, HIGH);
  pinMode(PIN_BOT_DEADMAN, BOTAO_NIVEL_ATIVO == HIGH ? INPUT_PULLDOWN : INPUT_PULLUP);
  pinMode(PIN_BOT_EMERG, BOTAO_NIVEL_ATIVO == HIGH ? INPUT_PULLDOWN : INPUT_PULLUP);
  delay(5);   // tempo para os níveis estabilizarem antes de ligar as interrupções

  // Potenciômetro alimentado pelos GPIOs (também no modo simulação, inofensivo)
  pinMode(PIN_POT_VCC, OUTPUT);
  digitalWrite(PIN_POT_VCC, HIGH);
  pinMode(PIN_POT_GND, OUTPUT);
  digitalWrite(PIN_POT_GND, LOW);

#if !MODO_SIMULACAO
  analogReadResolution(12);
  analogSetPinAttenuation(PIN_POT, ADC_11db);   // faixa ~0 a 3,1 V
#endif
#if USAR_CELULA && !MODO_SIMULACAO
  hx.begin(PIN_HX_SCK, PIN_HX_DT);
#else
  // HX711 não é lido: SCK fixo em nível baixo
  pinMode(PIN_HX_SCK, OUTPUT);
  digitalWrite(PIN_HX_SCK, LOW);
  pinMode(PIN_HX_DT, INPUT);
#endif

  carregar_config();
  mb_criar();
  ref_escrever(0);
  forca_escrever(0);

  est_lersens.configurar("LerSens", T_LERSENS_MS * 1000, D_LERSENS_US);
  est_pid.configurar("ExecPID", T_PID_MS * 1000, D_PID_US);
  est_rotfisio.configurar("RotFisio", T_ROTFISIO_MS * 1000, D_ROTFISIO_US);
  est_lercell.configurar("LerCell", T_LERCELL_MS * 1000, D_LERCELL_US);
  est_comunic.configurar("Comunic", T_TELEM_MS * 1000, D_COMUNIC_US);
  g_t_zerar_us = esp_timer_get_time();

  serial_printf("I,BOOT,versao=%s,exec=%s,nucleo_comunic=%d,sim=%d,deadman=%d,celula=%d,"
                "bt=%d,bt_nome=%s\n",
                VERSAO_FW, NOME_VERSAO, VERSAO_SEQUENCIAL ? 1 : NUCLEO_COMUNIC,
                MODO_SIMULACAO, USAR_DEADMAN, USAR_CELULA, USAR_BLUETOOTH,
                USAR_BLUETOOTH ? NOME_BLUETOOTH : "-");
  imprimir_cfg();
}

void sistema_ligar_interrupcoes() {
#if USAR_DEADMAN
  attachInterrupt(digitalPinToInterrupt(PIN_BOT_DEADMAN), isr_deadman, CHANGE);
#else
  (void)isr_deadman;
#endif
  attachInterrupt(digitalPinToInterrupt(PIN_BOT_EMERG), isr_emergencia, CHANGE);
#if USAR_CELULA && !MODO_SIMULACAO
  attachInterrupt(digitalPinToInterrupt(PIN_HX_DT), isr_hx_dout, FALLING);
#else
  (void)isr_hx_dout;
#endif
  enviar_evento(EV_BOOT);
}
