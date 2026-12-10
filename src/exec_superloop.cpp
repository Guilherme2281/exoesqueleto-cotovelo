// =============================================================================
//  exec_superloop.cpp - VERSÃO SEQUENCIAL (referência para comparação)
//
//  Um único laço, sem tarefas, filas, mutexes ou semáforos. As MESMAS funções
//  de sistema.cpp são chamadas em série, cada uma quando chega a sua hora
//  (executivo cíclico com agenda por tempo, "time-triggered"):
//
//    loop():
//      verificar_botoes()               <- dead man / emergência por VARREDURA
//      se houve emergência: processar_emergencia()
//      se venceu 5 ms:  job_lersens()
//      se venceu 10 ms: job_pid()
//      se venceu 20 ms: job_rotfisio()
//      se venceu 12 ms: job_lercell()
//      se venceu 20 ms: job_comunic()   <- serial, eventos, telemetria (+ CARGA)
//
//  Ordem = mesma ordem de prioridade da versão RTOS. Não há preempção: se uma
//  função demora (ex.: a serial esperando o buffer esvaziar, ou a CARGA), todas
//  as outras esperam, inclusive o PID e a varredura do dead man.
//
//  Limitações (documentar no relatório):
//   - sem preempção: o tempo de resposta de cada função soma o tempo das que
//     rodaram antes na mesma volta;
//   - o dead man só é visto uma vez por volta do laço (o RT3 cresce com a
//     duração da volta). Uma ISR só MARCA o instante da borda, para medir esse
//     atraso com o mesmo método da versão RTOS; ela não corta o motor;
//   - um só núcleo é usado (o laço do Arduino roda no núcleo 1).
//
//  Instrumentação idêntica à versão RTOS: liberação teórica = horário agendado.
// =============================================================================
#include "sistema.h"

#if VERSAO_SEQUENCIAL

struct Agenda {
  int64_t prox = 0;
  uint32_t T_us = 0;
  // true se a função já deve rodar; 'lib' recebe o horário em que deveria ter
  // começado. Se ficou para trás, as ativações atrasadas são executadas em
  // seguida (mesmo comportamento do xTaskDelayUntil).
  void iniciar(int64_t t, uint32_t periodo_us) { prox = t; T_us = periodo_us; }
  bool vencida(int64_t &lib) {
    if (esp_timer_get_time() < prox) return false;
    lib = prox;
    prox += T_us;
    return true;
  }
};

static Agenda ag_lersens, ag_pid, ag_rotfisio, ag_lercell, ag_comunic;

static inline void rodar(EstatTarefa &est, int64_t lib, void (*job)()) {
  int64_t t0 = est.inicio(lib);
  job();
  est.fim(t0);
}

static void job_rotfisio_sem_pedido() { job_rotfisio(false); }
static void job_rotfisio_com_pedido() { job_rotfisio(true); }

void setup() {
  sistema_iniciar();
  sistema_ligar_interrupcoes();
  int64_t t = esp_timer_get_time();
  ag_lersens.iniciar(t, T_LERSENS_MS * 1000);
  ag_pid.iniciar(t, T_PID_MS * 1000);
  ag_rotfisio.iniciar(t, T_ROTFISIO_MS * 1000);
  ag_lercell.iniciar(t, T_LERCELL_MS * 1000);
  ag_comunic.iniciar(t, T_TELEM_MS * 1000);
}

void loop() {
  int64_t lib;

  verificar_botoes();
  if (emergencia_pendente()) processar_emergencia();

  if (ag_lersens.vencida(lib)) rodar(est_lersens, lib, job_lersens);
  if (ag_pid.vencida(lib)) rodar(est_pid, lib, job_pid);

  if (ag_rotfisio.vencida(lib)) {
    bool pedido = consumir_pedido_inicio();
    if (!rotfisio_esperando()) {
      rodar(est_rotfisio, lib, job_rotfisio_sem_pedido);
    } else if (pedido) {
      est_rotfisio.reancorar();   // o tempo parado não conta como período
      rodar(est_rotfisio, lib, job_rotfisio_com_pedido);
    }
  }

  if (ag_lercell.vencida(lib)) rodar(est_lercell, lib, job_lercell);
  if (ag_comunic.vencida(lib)) rodar(est_comunic, lib, job_comunic);
}

#endif  // VERSAO_SEQUENCIAL
