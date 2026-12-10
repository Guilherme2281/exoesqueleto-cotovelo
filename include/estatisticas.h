#pragma once
// =============================================================================
//  Medição dos requisitos temporais na própria ESP32 (sem osciloscópio).
//  Usada IGUALMENTE pelas duas versões (RTOS e superloop), para que a
//  comparação use exatamente o mesmo método de medida.
//
//  Para cada ativação de uma função periódica:
//    liberacao  = instante em que ela DEVERIA começar (múltiplo do período)
//    inicio     = instante em que realmente começou
//    fim        = instante em que terminou
//
//  Métricas:
//    período real      = inicio(k) - inicio(k-1)          -> médio, mín, máx
//    jitter            = |período real - T|               -> máx e p99 (histograma)
//    atraso de início  = inicio - liberacao               -> máx (latência de despacho)
//    tempo de execução = fim - inicio                     -> médio, máx (WCET observado)
//    tempo de resposta = fim - liberacao                  -> médio, máx
//    deadline perdido  = tempo de resposta > D
//    atrasos           = a próxima liberação já tinha passado quando a ativação
//                        terminou (equivale a xTaskDelayUntil devolver pdFALSE)
//
//  Observação: na versão RTOS o tempo de execução é medido "de parede"; se a
//  tarefa for interrompida por outra de prioridade maior, esse tempo entra na conta.
// =============================================================================
#include <Arduino.h>

// Histograma do jitter em duas faixas: 10 us de resolução até 2 ms (versão RTOS)
// e 100 us de 2 ms a 22 ms (superloop sob carga).
#define EST_BINS_FINO   200
#define EST_BIN_FINO_US 10
#define EST_BINS_GROSSO 200
#define EST_BIN_GROSSO_US 100
#define EST_BINS (EST_BINS_FINO + EST_BINS_GROSSO)
#define EST_LIM_FINO_US (EST_BINS_FINO * EST_BIN_FINO_US)

struct EstatTarefa {
  const char *nome = "";
  uint32_t periodo_us = 0;
  uint32_t deadline_us = 0;

  int64_t  ultimo_inicio = 0;
  int64_t  liberacao_atual = 0;
  uint32_t n = 0;               // número de períodos medidos
  uint32_t n_exec = 0;          // número de ativações completas
  uint32_t periodo_min = UINT32_MAX;
  uint32_t periodo_max = 0;
  uint64_t periodo_soma = 0;
  uint32_t jitter_max = 0;
  uint32_t atraso_inicio_max = 0;
  uint32_t exec_max = 0;
  uint64_t exec_soma = 0;
  uint32_t resp_max = 0;
  uint64_t resp_soma = 0;
  uint32_t deadlines_perdidos = 0;
  uint32_t atrasos = 0;
  uint16_t hist[EST_BINS] = {0};

  // O pedido vem de outra tarefa/núcleo; quem zera é a própria função medida
  // (dentro de inicio()), evitando condição de corrida.
  volatile bool pedido_zerar = false;

  void configurar(const char *nm, uint32_t T_us, uint32_t D_us) {
    nome = nm;
    periodo_us = T_us;
    deadline_us = D_us;
  }

  // Esquece a ativação anterior (ex.: rotina que ficou parada esperando o gatilho,
  // para o tempo parado não ser contado como período)
  void reancorar() { ultimo_inicio = 0; }

  // Chamar no início de cada ativação, passando o instante de liberação teórico.
  int64_t inicio(int64_t liberacao) {
    if (pedido_zerar) zerar();
    int64_t agora = esp_timer_get_time();
    liberacao_atual = liberacao;
    int64_t atraso = agora - liberacao;
    if (atraso > 0 && (uint32_t)atraso > atraso_inicio_max) atraso_inicio_max = (uint32_t)atraso;
    if (ultimo_inicio != 0) {
      uint32_t p = (uint32_t)(agora - ultimo_inicio);
      if (p < periodo_min) periodo_min = p;
      if (p > periodo_max) periodo_max = p;
      periodo_soma += p;
      uint32_t j = (p > periodo_us) ? (p - periodo_us) : (periodo_us - p);
      if (j > jitter_max) jitter_max = j;
      uint32_t bin = (j < EST_LIM_FINO_US) ? j / EST_BIN_FINO_US
                     : EST_BINS_FINO + (j - EST_LIM_FINO_US) / EST_BIN_GROSSO_US;
      if (bin >= EST_BINS) bin = EST_BINS - 1;
      if (hist[bin] < UINT16_MAX) hist[bin]++;
      n++;
    }
    ultimo_inicio = agora;
    return agora;
  }

  // Chamar no fim de cada ativação
  void fim(int64_t t_inicio) {
    int64_t agora = esp_timer_get_time();
    uint32_t e = (uint32_t)(agora - t_inicio);
    int64_t r64 = agora - liberacao_atual;
    uint32_t r = r64 > 0 ? (uint32_t)r64 : e;
    if (e > exec_max) exec_max = e;
    exec_soma += e;
    if (r > resp_max) resp_max = r;
    resp_soma += r;
    if (r > deadline_us) deadlines_perdidos++;
    if (r > periodo_us) atrasos++;   // passou da próxima liberação
    n_exec++;
  }

  // Limite superior do bin onde cai o percentil 99 (resolução de 10 ou 100 us)
  uint32_t jitter_p99() const {
    if (n == 0) return 0;
    uint32_t alvo = (uint32_t)(n * 0.99f), acum = 0;
    for (int i = 0; i < EST_BINS; i++) {
      acum += hist[i];
      if (acum >= alvo) {
        return (i < EST_BINS_FINO) ? (uint32_t)(i + 1) * EST_BIN_FINO_US
               : EST_LIM_FINO_US + (uint32_t)(i - EST_BINS_FINO + 1) * EST_BIN_GROSSO_US;
      }
    }
    return EST_LIM_FINO_US + EST_BINS_GROSSO * EST_BIN_GROSSO_US;
  }

  void zerar() {
    ultimo_inicio = 0;
    n = 0;
    n_exec = 0;
    periodo_min = UINT32_MAX;
    periodo_max = 0;
    periodo_soma = 0;
    jitter_max = 0;
    atraso_inicio_max = 0;
    exec_max = 0;
    exec_soma = 0;
    resp_max = 0;
    resp_soma = 0;
    deadlines_perdidos = 0;
    atrasos = 0;
    memset(hist, 0, sizeof(hist));
    pedido_zerar = false;
  }
};

// Latências de eventos (RT1, RT3)
struct MedLatencia {
  volatile uint32_t ultimo = 0, maximo = 0, minimo = UINT32_MAX, n = 0;
  volatile uint64_t soma = 0;
  void registrar(uint32_t v) {
    ultimo = v;
    if (v > maximo) maximo = v;
    if (v < minimo) minimo = v;
    soma += v;
    n++;
  }
  void zerar() { ultimo = maximo = n = 0; minimo = UINT32_MAX; soma = 0; }
};
