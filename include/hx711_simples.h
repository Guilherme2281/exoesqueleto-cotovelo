#pragma once
// Leitura do HX711 (canal A, ganho 128) sem biblioteca externa e sem bloquear:
// a função só lê quando o dado está pronto (DT em nível baixo).
//
// Instrumentação do RT1: uma interrupção na borda de DESCIDA do DT marca o
// instante em que o HX711 avisou "dado novo pronto". Enquanto os 25 pulsos de
// SCK são gerados o DT também muda de nível; essas bordas são ignoradas pela
// flag 'lendo'.
#include <Arduino.h>

class HX711Simples {
public:
  void begin(uint8_t pin_sck, uint8_t pin_dt) {
    sck_ = pin_sck;
    dt_ = pin_dt;
    pinMode(sck_, OUTPUT);
    pinMode(dt_, INPUT_PULLUP);   // desconectado = alto = "sem dado"
    digitalWrite(sck_, LOW);
  }

  bool pronto() const { return digitalRead(dt_) == LOW; }

  // Chamar só quando pronto() == true. Leva ~60 us.
  // A seção crítica evita que o pulso de SCK passe de 60 us (o HX711 desligaria).
  int32_t ler() {
    uint32_t valor = 0;
    lendo = true;
    portENTER_CRITICAL(&mux_);
    for (int i = 0; i < 24; i++) {
      digitalWrite(sck_, HIGH);
      delayMicroseconds(1);
      valor = (valor << 1) | (digitalRead(dt_) ? 1u : 0u);
      digitalWrite(sck_, LOW);
      delayMicroseconds(1);
    }
    // 25º pulso: próxima leitura no canal A com ganho 128
    digitalWrite(sck_, HIGH);
    delayMicroseconds(1);
    digitalWrite(sck_, LOW);
    portEXIT_CRITICAL(&mux_);   // a borda pendente do DT é atendida aqui, ainda com lendo = true
    lendo = false;

    // Estende o sinal de 24 para 32 bits
    if (valor & 0x800000) valor |= 0xFF000000;
    return (int32_t)valor;
  }

  // Escritos pela ISR / pela leitura
  volatile bool lendo = false;
  volatile uint32_t t_borda_dout_us = 0;  // última borda de descida do DT (dado pronto), us (32 bits)

private:
  uint8_t sck_ = 0;
  uint8_t dt_ = 0;
  portMUX_TYPE mux_ = portMUX_INITIALIZER_UNLOCKED;
};
