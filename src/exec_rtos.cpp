// =============================================================================
//  exec_rtos.cpp - VERSÃO CONCORRENTE (FreeRTOS na ESP32)
//
//  Cada funcionalidade de sistema.cpp vira uma tarefa com prioridade própria.
//  Escalonamento preemptivo por prioridade fixa (rate monotonic: menor
//  período -> maior prioridade), ativação periódica com xTaskDelayUntil.
//
//  Tarefa          Prio  Núcleo  Ativação                          T       D
//  Task_DeadMan     5      1     ISR -> semáforo binário (+ varredura a cada 20 ms)
//  Task_LerSens     4      1     periódica                         5 ms    3 ms
//  Task_ExecPID     3      1     periódica                        10 ms    5 ms
//  Task_RotFisio    2      1     notificação (gatilho) + periódica 20 ms   20 ms
//  Task_LerCell     2      1     periódica                        12 ms    8 ms
//  Task_Comunic     1   0 (ou 1) periódica                        20 ms   20 ms
//
//  NUCLEO_COMUNIC = 1 (ambiente rtos_1nucleo) coloca a comunicação no mesmo
//  núcleo do controle: separa o efeito das PRIORIDADES do efeito do PARALELISMO.
// =============================================================================
#include "sistema.h"

#if !VERSAO_SEQUENCIAL

static TaskHandle_t h_tarefas[6] = {NULL};

// Converte o tick de liberação (o 'wake' do xTaskDelayUntil) em microssegundos,
// para a estatística calcular atraso de início e tempo de resposta.
//
// Âncora: o primeiro início da tarefa. Proteção contra deriva entre o tick do
// FreeRTOS e o esp_timer (não deve existir na placa, pois vêm do mesmo cristal,
// mas existe no emulador):
//  - a liberação nunca pode ser depois do início: se a estimativa passar do
//    início, a âncora é puxada para trás;
//  - se, numa janela de 200 ativações, o MENOR atraso de início passar de
//    100 us, a âncora é avançada desse valor (atraso mínimo que nunca some = deriva).
struct Liberacao {
  TickType_t tick0 = 0;
  int64_t us0 = 0;
  bool ancorado = false;
  int64_t min_janela = INT64_MAX;
  uint32_t n_janela = 0;

  int64_t em(TickType_t wake) {
    int64_t agora = esp_timer_get_time();
    if (!ancorado) {
      tick0 = wake;
      us0 = agora;
      ancorado = true;
    }
    int64_t lib = us0 + (int64_t)(TickType_t)(wake - tick0) * portTICK_PERIOD_MS * 1000LL;
    int64_t atraso = agora - lib;
    if (atraso < 0) {          // estimativa adiantada: corrige já
      us0 += atraso;
      lib = agora;
      atraso = 0;
    }
    if (atraso < min_janela) min_janela = atraso;
    if (++n_janela >= 200) {
      if (min_janela > 100) us0 += min_janela;   // vale a partir da próxima ativação
      min_janela = INT64_MAX;
      n_janela = 0;
    }
    return lib;
  }
};

// Corpo comum das tarefas periódicas: mede, executa, dorme até a próxima liberação
static void laco_periodico(EstatTarefa &est, void (*job)(), uint32_t T_ms) {
  Liberacao lib;
  TickType_t wake = xTaskGetTickCount();
  for (;;) {
    int64_t t0 = est.inicio(lib.em(wake));
    job();
    est.fim(t0);
    xTaskDelayUntil(&wake, pdMS_TO_TICKS(T_ms));
  }
}

// ---- Task_DeadMan (P5): acordada pela ISR; também faz varredura redundante ----
static void Task_DeadMan(void *) {
  for (;;) {
    if (xSemaphoreTake(sem_deadman, pdMS_TO_TICKS(20)) == pdTRUE) {
      processar_emergencia();
    } else {
      verificar_botoes();   // caso alguma borda tenha sido perdida
    }
  }
}

static void Task_LerSens(void *) { laco_periodico(est_lersens, job_lersens, T_LERSENS_MS); }
static void Task_ExecPID(void *) { laco_periodico(est_pid, job_pid, T_PID_MS); }
static void Task_LerCell(void *) { laco_periodico(est_lercell, job_lercell, T_LERCELL_MS); }
static void Task_Comunic(void *) { laco_periodico(est_comunic, job_comunic, T_TELEM_MS); }

// ---- Task_RotFisio (P2): bloqueada até a notificação; depois periódica ----
static void Task_RotFisio(void *) {
  Liberacao lib;
  TickType_t wake = xTaskGetTickCount();
  for (;;) {
    bool inicio = false;
    if (rotfisio_esperando()) {
      // Bloqueia até o gatilho da célula de carga (ou START sem gatilho)
      if (ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(100)) == 0) continue;
      wake = xTaskGetTickCount();
      lib = Liberacao();          // nova âncora de tempo
      est_rotfisio.reancorar();   // o tempo parado não conta como período
      inicio = true;
    }
    int64_t t0 = est_rotfisio.inicio(lib.em(wake));
    job_rotfisio(inicio);
    est_rotfisio.fim(t0);
    if (rotfisio_esperando()) continue;   // rotina terminou/abortou: volta a bloquear
    xTaskDelayUntil(&wake, pdMS_TO_TICKS(T_ROTFISIO_MS));
  }
}

void setup() {
  sistema_iniciar();

  // LerSens é criada primeiro (prioridade maior que a do setup): roda na hora
  // e a mailbox de posição já tem valor quando o PID começar.
  xTaskCreatePinnedToCore(Task_DeadMan, "DeadMan", 3072, NULL, 5, &h_tarefas[0], 1);
  xTaskCreatePinnedToCore(Task_LerSens, "LerSens", 3072, NULL, 4, &h_tarefas[1], 1);
  xTaskCreatePinnedToCore(Task_ExecPID, "ExecPID", 4096, NULL, 3, &h_tarefas[2], 1);
  xTaskCreatePinnedToCore(Task_RotFisio, "RotFisio", 4096, NULL, 2, &h_tarefas[3], 1);
  xTaskCreatePinnedToCore(Task_LerCell, "LerCell", 3072, NULL, 2, &h_tarefas[4], 1);
  xTaskCreatePinnedToCore(Task_Comunic, "Comunic", 6144, NULL, 1, &h_tarefas[5], NUCLEO_COMUNIC);
  sistema_registrar_tarefas(h_tarefas[3], h_tarefas, 6);

  sistema_ligar_interrupcoes();
}

// No FreeRTOS o loop não é usado: a tarefa do Arduino é apagada
void loop() {
  vTaskDelete(NULL);
}

#endif  // !VERSAO_SEQUENCIAL
