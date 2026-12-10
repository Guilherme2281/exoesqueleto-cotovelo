# Simple Pong com o exoesqueleto

Jogo de reabilitação inspirado no "Simple Pong" do projeto Exo Arm (IEEE UNSW): a raquete da direita segue o braço do paciente em vez do mouse.

## Como funciona
- O jogo **só lê** a telemetria que o firmware já envia pela USB (`T,...,ang,...,forca,...`, 50 Hz).
- Ele não envia nenhum comando de movimento. Só envia `TELEM,1`, para garantir que a telemetria esteja ligada.
- Não precisa mudar nada no firmware: funciona com qualquer versão (`rtos`, `rtos_1nucleo`, `superloop`) e também no modo simulação.

**Controle da raquete:**

| Modo | Sensor | Como o paciente joga |
|---|---|---|
| **Força** (recomendado) | célula de carga | exoesqueleto PARADO; empurrar sobe a raquete, puxar desce (exercício isométrico) |
| **Ângulo** | potenciômetro | mover o cotovelo: mais flexão = raquete mais alta. Com o motor parado, a redução do servo pode ser pesada para mover à mão |

**Calibrar amplitude (5 s):** o paciente usa toda a faixa que consegue (força mínima e máxima, ou menor e maior ângulo) e essa faixa vira a altura inteira da tela. Um paciente fraco ou com pouca amplitude também consegue alcançar a raquete em toda a tela.

**Segurança:** se o firmware entrar em EMERGÊNCIA ou o sinal sumir, o jogo pausa sozinho.

## Como rodar
```
cd pong
python pong_exo.py                 # escolhe a porta na janela e clica em Conectar
python pong_exo.py --porta COM5
python pong_exo.py --porta COM5 --celular   # contra o fisioterapeuta no celular
python pong_exo.py --demo          # sem ESP32: a raquete segue o mouse
```
Feche a interface principal e o Monitor Serial antes: a porta só abre em um programa por vez.

**Bluetooth:** escolha a porta marcada `COMx - Bluetooth` (ou `--porta COMx`). O jogo é igual: só a telemetria é usada. Para jogar sem cabo, deixe a interface principal no cabo e o Pong no Bluetooth, ou só o Pong.

**Antes de jogar no modo Força:** faça `TARA` e `CALFORCA` (interface principal ou Monitor Serial). Sem calibração a força aparece em contagens do HX711, mas a calibração de amplitude do jogo compensa isso.

## Fisioterapeuta jogando pelo celular
O fisioterapeuta controla a raquete da **esquerda** pelo navegador do celular, contra o paciente.

1. PC e celular na **mesma rede Wi-Fi**. A rede da universidade (eduroam) costuma bloquear a comunicação entre aparelhos: use o **roteador do celular** e conecte o PC nele.
2. No jogo, escolha **Adversário: Celular** (ou rode `python pong_exo.py --porta COM5 --celular`).
3. O endereço aparece na tela, por exemplo `http://192.168.43.120:8080`. Abra no navegador do celular, **na horizontal**.
4. Na primeira vez, o Windows pergunta se o Python pode usar a rede: permita em **Redes privadas**.
5. Clique **▶ Jogar** no PC. O fisioterapeuta arrasta o dedo para mover a raquete.

Detalhes:
- Se o celular desconectar (tela bloqueada, Wi-Fi caiu), o jogo **pausa** até ele voltar.
- O celular recebe o estado do jogo ~30 vezes por segundo, por um servidor web simples do próprio Python (`servidor_celular.py`, sem instalar nada).
- O servidor só recebe a posição da raquete. Ele não tem acesso à ESP32 nem envia comandos ao exoesqueleto.
- O fisioterapeuta controla a dificuldade jogando: devolve bolas mais fáceis ou mais difíceis conforme o paciente.

## Partida
1. Escolha o controle, o nível (velocidade da bola e da CPU) e a duração.
2. **Calibrar amplitude**, depois **▶ Jogar**.
3. A bola acelera 5 % a cada rebatida. O ponto em que a bola toca a raquete muda o ângulo de saída.
4. No fim aparecem o placar, as rebatidas, a maior sequência e a **amplitude usada**. Digite o nome do paciente para salvar no ranking.

## Inverter o sentido
Se empurrar a braçadeira descer a raquete (ou dobrar o braço descer), marque **Inverter** na barra de cima. Isso vale só para o jogo; a ESP continua igual (para inverter a força em tudo, use `ESCALA` com o sinal trocado).

## Sessão de jogo (modo guiado)
Clique **Sessão de jogo...** e preencha o paciente, o número de partidas, a duração de cada uma e o descanso. A sessão:
1. calibra a amplitude no início (5 s, opcional);
2. faz uma contagem "Partida N de M, prepare-se!" e joga;
3. entre as partidas, mostra o resultado e a contagem do descanso;
4. no fim, abre um **resumo** (rebatidas por partida, média, maior amplitude, evolução da primeira para a última) e grava tudo em `pong/sessoes.csv`. Cada partida também entra no ranking.

Ela usa o controle, o adversário e o nível escolhidos na janela principal. O botão vira **■ Parar sessão** para interromper.

## Celular: controle da raquete
- O dedo **arrasta** a raquete a partir de onde ela está: tocar na tela não faz a raquete pular.
- **Sensibilidade** (botões − / + no topo da página, de 0,2 a 2,0; padrão 0,6): quanto a raquete anda para cada movimento do dedo. Fica salva no navegador do celular.
- No jogo, a raquete do fisioterapeuta anda com velocidade limitada, então atrasos da rede não fazem ela "teletransportar". Na tela do celular, a raquete cheia é a posição real e o contorno é para onde o dedo está levando.

## Ranking
Fica em `pong/ranking.json`, ordenado por rebatidas. Cada partida guarda nome, data, modo, adversário (CPU ou Fisio), nível, duração, pontos, rebatidas, sequência máxima e amplitude usada. Esses dados também servem para acompanhar a evolução do paciente entre sessões.
