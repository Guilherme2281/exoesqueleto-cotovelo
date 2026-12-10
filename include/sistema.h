#pragma once
// =============================================================================
//  sistema.h - Núcleo comum do firmware do exoesqueleto (SEM0544)
//
//  As FUNCIONALIDADES (ler sensor, PID, rotina, célula de carga, comunicação,
//  segurança) ficam em src/sistema.cpp e são IGUAIS nas duas versões.
//  O que muda é só o EXECUTIVO, isto é, quem chama cada função e quando:
//    - src/exec_rtos.cpp       versão concorrente (FreeRTOS: tarefas, prioridades,
//                              filas, mutex, semáforo, notificação, 2 núcleos)
//    - src/exec_superloop.cpp  versão sequencial (laço único com agenda por tempo)
//  A escolha é feita pelo ambiente do PlatformIO (platformio.ini).
// =============================================================================
#include <Arduino.h>
#include "config.h"
#include "estatisticas.h"

#define VERSAO_FW "3.1-bt"

#if VERSAO_SEQUENCIAL
  #define NOME_VERSAO "superloop"
#else
  #define NOME_VERSAO "rtos"
#endif

// Estatísticas temporais de cada função periódica (lidas pelo comando STATS)
extern EstatTarefa est_lersens, est_pid, est_rotfisio, est_lercell, est_comunic;

// ---- Inicialização (chamada pelo setup() de cada executivo) -----------------
void sistema_iniciar();          // pinos, PWM, serial, ADC, HX711, config, mailboxes
void sistema_ligar_interrupcoes(); // ISRs dos botões e do DOUT do HX711 (depois das tarefas)

// ---- Funcionalidades: UMA ativação de cada (sem laço e sem espera) ----------
void job_lersens();               // T =  5 ms  lê e filtra o potenciômetro + limites
void job_pid();                   // T = 10 ms  malha de posição
bool rotfisio_esperando();        // true = rotina parada, esperando um início
void job_rotfisio(bool pedido_inicio);  // T = 20 ms  referência da fisioterapia
void job_lercell();               // T = 12 ms  célula de carga + gatilho
void job_comunic();               // T = 20 ms  protocolo serial com o PC

// ---- Segurança ---------------------------------------------------------------
// Varredura dos botões (dead man e emergência). Na versão RTOS é a redundância
// da Task_DeadMan; no superloop é o ÚNICO mecanismo de detecção.
void verificar_botoes();
// Termina o tratamento de uma emergência (zera o PWM, mede o RT3, gera eventos).
// RTOS: chamada pela Task_DeadMan ao receber o semáforo.
// Superloop: chamada pelo laço quando emergencia_pendente() devolve true.
void processar_emergencia();
bool emergencia_pendente();       // consome o aviso (só usado no superloop)

// ---- Integração com o executivo RTOS ----------------------------------------
#if !VERSAO_SEQUENCIAL
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
extern SemaphoreHandle_t sem_deadman;          // ISR -> Task_DeadMan
void sistema_registrar_tarefas(TaskHandle_t rotfisio, TaskHandle_t *todas, int n);
#else
bool consumir_pedido_inicio();    // superloop: gatilho/START pediu início da rotina
#endif
