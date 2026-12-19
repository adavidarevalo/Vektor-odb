# Manual de uso do Vektor OBD

**Idioma:** [Español](MANUAL.md) · [English](MANUAL.en.md) · Português

O Vektor OBD transforma um adaptador **vLinker FS** e o seu computador com Ubuntu num scanner de diagnóstico com gráficos ao vivo, uma "caixa-preta" de condução e um copiloto de IA que raciocina com os dados medidos no seu carro.

As capturas deste manual foram feitas com o **simulador** incluído e a IA simulada (`--mock-ai`), então você pode reproduzir tudo sem carro. A IA simulada sempre responde em espanhol; o copiloto real responde no idioma escolhido em Configurações.

> **Vai testar com o seu carro?** A lista passo a passo está em espanhol: [PRUEBA-ELANTRA.md](PRUEBA-ELANTRA.md).

---

## Conteúdo

1. [Antes de começar](#1-antes-de-começar)
2. [Abrir o app](#2-abrir-o-app)
3. [A tela principal](#3-a-tela-principal)
4. [Diagnóstico estacionado](#4-diagnóstico-estacionado)
5. [Rodando / caixa-preta](#5-rodando--caixa-preta)
6. [Sessões gravadas](#6-sessões-gravadas)
7. [Comparar antes e depois](#7-comparar-antes-e-depois)
8. [Módulos / DIDs](#8-módulos--dids)
9. [Monitor CAN](#9-monitor-can)
10. [Conhecimento do veículo](#10-conhecimento-do-veículo)
11. [Automonitoramento (Mode 06)](#11-automonitoramento-mode-06)
12. [Meu carro: manutenção, bateria, consumo e relatório](#12-meu-carro-manutenção-bateria-consumo-e-relatório)
13. [Configurações](#13-configurações)
14. [Copiloto de IA](#14-copiloto-de-ia)
15. [Dados de referência: OBDex e NHTSA](#15-dados-de-referência-obdex-e-nhtsa)
16. [Linha de comando](#16-linha-de-comando)
17. [Privacidade: o que vai para a internet](#17-privacidade-o-que-vai-para-a-internet)
18. [Solução de problemas](#18-solução-de-problemas)

---

## 1. Antes de começar

**O que você precisa**

- Um adaptador **vLinker FS** (USB) ligado à porta OBD-II do carro (embaixo do volante).
- Ubuntu com o app instalado em `vektor-obd/.venv` (veja o README do projeto).
- Opcional: uma chave de API do Claude, DeepSeek ou Kimi para o copiloto de IA. Sem chave, todo o resto funciona.

**Permissões da porta USB (uma vez só)**

```bash
sudo usermod -aG dialout $USER
```

Saia da sessão e entre de novo. Se `/dev/ttyUSB0` aparece e some, o serviço de leitores braille está capturando a porta:

```bash
sudo systemctl mask brltty-udev.service
```

**Com o carro**

1. Ligue o vLinker FS na porta OBD-II e no computador.
2. Ligue a ignição (**ON**) ou dê a partida. Muitas leituras (trims, Mode 06) só fazem sentido com o motor ligado e quente.

---

## 2. Abrir o app

**Se você instalou o pacote .deb** (baixado da web): dê dois cliques em `vektor-obd_<versão>_amd64.deb` e clique em **Instalar** na Central de aplicativos (ou num terminal: `sudo apt install ./vektor-obd_<versão>_amd64.deb`). Depois abra o **Vektor OBD** pelo menu de aplicativos. No terminal, `vektor` aceita os mesmos comandos abaixo sem o `.venv/bin/` (por exemplo `vektor ui --mock suv-v6-maf --mock-ai`). Para usar o vLinker, seu usuário precisa estar no grupo `dialout` (veja a [seção 1](#1-antes-de-começar)). Para desinstalar: `sudo apt remove vektor-obd`; suas sessões, casos e notas são mantidos.

**No Windows:** execute `vektor-obd-<versão>-windows-x64-setup.exe`. Se aparecer «O Windows protegeu o computador», clique em **Mais informações → Executar assim mesmo** (o instalador não tem assinatura digital). Não pede administrador. Abra o **Vektor OBD** pelo menu Iniciar. O vLinker aparece como uma porta `COM` (por exemplo `COM3`); se não aparecer no Gerenciador de Dispositivos, instale o driver do chip USB-serial.

**No macOS (Apple Silicon):** abra `vektor-obd-<versão>-macos-arm64.dmg` e arraste o **Vektor OBD** para **Aplicativos**. Na primeira vez o macOS bloqueia por não ter assinatura da Apple: vá em **Ajustes do Sistema → Privacidade e Segurança** e clique em **Abrir Mesmo Assim**. O vLinker aparece como `/dev/cu.usbserial-…`.

**Se você trabalha a partir do código-fonte:**

Rode todos os comandos a partir da pasta do projeto. O caminho tem um espaço, então vai entre aspas:

```bash
cd "/home/adavid/Desktop/Vektor OBD/vektor-obd"
```

| Para… | Comando |
|---|---|
| Usar o carro real | `.venv/bin/vektor ui` |
| Forçar uma porta | `.venv/bin/vektor ui --port /dev/ttyUSB0` |
| Testar sem carro (simulador) | `.venv/bin/vektor ui --mock suv-v6-maf` |
| Testar sem carro e sem gastar IA | `.venv/bin/vektor ui --mock suv-v6-maf --mock-ai` |
| Trabalhar sem internet | acrescente `--offline` |
| Abrir em português uma vez | `VEKTOR_LANG=pt .venv/bin/vektor ui` |

Para ter um ícone no menu de aplicativos do Ubuntu:

```bash
.venv/bin/vektor desktop
```

Sem `--port`, o app procura o adaptador sozinho: `/dev/vlinker`, depois `/dev/ttyUSB*` e `/dev/ttyACM*`.

**Na primeira vez que você conecta um carro**, o app lê o VIN e, em segundo plano, baixa e guarda os dados de referência desse modelo: a base completa de códigos, recalls, reclamações e boletins técnicos (veja a [seção 15](#15-dados-de-referência-obdex-e-nhtsa)). Leva uns 30–50 segundos e você pode continuar usando o app enquanto isso; o andamento aparece na barra de status embaixo.

---

## 3. A tela principal

![Tela principal no modo Estacionado](img/pt/01-parked.png)

**Barra superior** (da esquerda para a direita)

- **Estado do adaptador**: ponto verde = conectado; embaixo, a porta e o protocolo.
- **Veículo**: ano, marca, modelo, motor e VIN.
- **Hodômetro**: `01 A6 · ECU` se o computador do carro o informa diretamente, `Estimado` se é calculado. **✎ Editar** permite corrigi-lo com a leitura do painel.
- **Estacionado / Diagnóstico ↔ Rodando / Caixa-preta**: muda o modo de amostragem.
- **Conectar / Desconectar**.
- **⚡ Capture Snapshot & Ask AI**: congela os últimos 60 s de dados e os entrega ao copiloto.

**Menu esquerdo**: as telas do app. Atalhos de teclado **Ctrl+1 … Ctrl+9** e **Ctrl+0** (Configurações).

**Barra lateral direita**: o copiloto de IA ([seção 14](#14-copiloto-de-ia)). Oculte-a com o **✕** do painel, com o botão **◨ Copiloto** do cabeçalho ou com **Ctrl+Shift+A**; ela se abre sozinha quando você pede uma análise. O app lembra se você a deixou oculta.

**Barra de status (embaixo)**: mensagens do app (conexão, gravação, pré-carregamento de dados) e o banco de dados em uso.

---

## 4. Diagnóstico estacionado

É a tela para verificar o carro parado ou em marcha lenta (**Ctrl+1**).

**Indicadores (em cima)**: tensão, temperatura do arrefecimento, **Total fuel trim** por banco (curto + longo prazo) e RPM/carga. As cores avisam: verde normal, âmbar atenção, vermelho fora da faixa. O que o seu carro não tem aparece como `N/A`.

**Telemetria ao vivo**: por padrão, gráficos separados para fuel trims (guias em ±10 %), RPM, temperaturas e tensão. Clique em **📈 Sinais…** para escolher o que plotar:

- Marque os sensores que quer ver: **sensores de oxigênio** (B1S1, B1S2…), MAF, MAP, avanço de ignição, carga, acelerador, temperaturas, nível de combustível e qualquer outro PID que o carro informe, além dos DIDs do perfil que já estejam sendo lidos.
- Use a busca (por exemplo `O2`, `MAF` ou `010C`) ou os atalhos **Padrão**, **Sensores O2 e trims** e **Nenhum**. Até 16 sinais de uma vez.
- Cada grandeza fica na sua própria escala. Os sensores de oxigênio dividem um painel de 0 a 1,1 V com uma guia em 0,45 V: um sensor dianteiro saudável oscila rápido entre ~0,1 e ~0,9 V; o traseiro (S2) deve ficar mais estável.
- Sem carro conectado, todos os PIDs são listados; os que o carro não tiver aparecem como `N/A`.
- A escolha é salva e usada na próxima vez que você abrir o app.

**Códigos de falha (DTC)**

- Cada código mostra o seu estado: **Active** (confirmado), **Pending** (pendente) ou **Permanent**, e o selo **Active MIL** se a luz de injeção (*check engine*) estiver acesa.
- A descrição vem da base local OBDex. Passe o mouse sobre um código para ver a gravidade e as causas mais comuns.
- **⟷** marca códigos relacionados entre si. Acima da tabela você verá grupos como *«Grupo 1: P0171, P0174 estão vinculados: provavelmente um mesmo problema»*. Cuide primeiro do que aparece como possível causa raiz.
- **⚠ Códigos do fabricante** (por exemplo P1xxx, B1xxx, U1xxx): o significado depende da marca, do ano e do módulo. Confirme no manual de serviço.
- **Esta lista é só motor e emissões** (OBD-II). Se a luz do **airbag**, do **ABS** ou da **pressão dos pneus** estiver acesa, clique em **Outros módulos…**: abre *Módulos / DIDs* e faz a varredura desses módulos ([seção 8](#8-módulos--dids)).
- **Reler** lê os códigos de novo. **Apagar códigos** apaga a luz e reinicia os monitores de emissões; pede confirmação. Apague só depois do reparo: apagar antes esconde a evidência e o carro não passa numa inspeção até completar um ciclo de condução.
- **📄 Relatório PDF** gera o relatório para a oficina ([seção 12](#12-meu-carro-manutenção-bateria-consumo-e-relatório)).

**Freeze frame**: as condições do motor no momento em que o código foi registrado (carga, temperatura, trims, RPM, velocidade). **Explicar com IA** envia ao copiloto.

**Monitores de emissões**: **Pronto**, **Incompleto** ou **N/A** para catalisador, EVAP, sensores de oxigênio etc.

**● Gravar no SQLite** salva tudo o que você vê como uma sessão, para revisar depois em **Sessões**.

---

## 5. Rodando / caixa-preta

![Modo Rodando com gravação ativa](img/pt/02-driving.png)

Clique em **Rodando / Caixa-preta** em cima (ou **Ctrl+2**). A amostragem fica mais rápida (a cada 0,25 s) e a tela mostra seis leituras grandes, legíveis num relance: RPM, velocidade, arrefecimento, carga, total fuel trim e tensão.

- **● Iniciar gravação** começa a salvar. A faixa vermelha **REC** mostra a sessão, a duração e as amostras. **Parar gravação** encerra.
- **⚑ Drop Marker** salva uma marca com hora naquele instante. Use os chips (*subida com carga*, *marcha lenta com A/C*, *falha ao acelerar*, *ruído / vibração*) ou escreva a sua própria nota. As marcas aparecem depois na sessão.
- **Alertas**: arrefecimento alto, tensão fora da faixa com o motor ligado ou um código novo. Aparecem como uma faixa breve com um bipe; nunca abrem janelas que distraiam.
- Se o USB se desconecta ou o motor é desligado, a sessão se encerra sozinha e fica salva com o motivo.

> **Segurança:** não mexa no computador enquanto dirige. Peça a um acompanhante para marcar os eventos, ou revise depois.

---

## 6. Sessões gravadas

![Tela de sessões](img/pt/03-sessions.png)

**Ctrl+3**. À esquerda, a lista de sessões gravadas. Ao escolher uma:

- Você vê os gráficos da sessão inteira, com as marcas como linhas âmbar.
- **▶ Reproduzir** a 1×, 4×, 16× ou 60×, ou arraste o cursor: a tabela da direita mostra o valor de cada sensor naquele instante. Clique duas vezes numa marca para ir àquele momento.
- **Comparar com** sobrepõe outra sessão em linha pontilhada.
- **Exportar snapshot JSON** salva o resumo da sessão.
- **⚡ Analisar sessão com IA** envia a sessão completa ao copiloto.

**Excluir sessões**: selecione uma ou várias (Ctrl+clique ou Shift+clique) e clique em **Excluir** ou na tecla **Delete**. Pede confirmação e apaga as amostras, marcadores e leituras de módulos dessas sessões; não pode ser desfeito. As conversas com a IA e os códigos registrados são mantidos. A sessão que está sendo gravada não pode ser excluída até ser parada.

---

## 7. Comparar antes e depois

![Comparação de sessões](img/pt/04-compare.png)

**Ctrl+4**. Serve para verificar se um reparo funcionou.

1. Escolha a sessão **Baseline (antes)** e a de **Teste (depois)**.
2. Escreva o que você reparou (por exemplo, *«troquei a mangueira PCV»*).
3. Clique em **Comparar**.

O **veredito** diz se melhorou, piorou ou se é **inconclusivo**, e por quê: por exemplo, se as sessões são curtas demais, se o motor não chegou à temperatura ou se foram gravadas em modos diferentes. A tabela de **métricas** compara trims, temperaturas, tensões e códigos (os resolvidos e os que persistem).

**⚡ Validar reparo com IA** pede ao copiloto uma opinião com as duas sessões. Você também pode exportar para Markdown, CSV ou JSON.

> Para que a comparação seja válida, grave as duas sessões em condições parecidas: mesmo modo, motor quente e pelo menos uns dois minutos.

---

## 8. Módulos / DIDs

**Ctrl+5**. Esta tela tem duas partes que servem para coisas diferentes.

### 8.1 Códigos de todos os módulos (luzes de airbag, ABS, pneus…)

![Varredura de módulos](img/pt/15-module-scan.png)

Um carro moderno tem muitos computadores («módulos»): motor, transmissão, airbag (SRS), freios (ABS/ESC), pressão dos pneus (TPMS), carroceria (BCM), painel de instrumentos… O OBD-II padrão, que é o que a tela *Estacionado* mostra, **só conversa com o motor e a transmissão**. Por isso uma luz de airbag ou de pneus não aparece ali: o código está guardado no próprio módulo.

1. Ignição **ON** (ou motor ligado) e o vLinker conectado.
2. Clique em **Varrer módulos** (ou **Outros módulos…** em Estacionado). Leva uns 10–20 segundos.
3. Se o módulo da luz não aparecer, use **Varredura completa** (1–2 minutos; testa todos os endereços).

A tabela mostra primeiro o que acende luzes de aviso:

| Coluna | O que significa |
|---|---|
| **Módulo** | Nome provável conforme a marca (ou «Módulo 7D2» se não for conhecido) e a linguagem que ele fala: UDS ou KWP |
| **Endereço CAN** | Onde respondeu no barramento CAN («· MS-CAN» se foi pelo barramento de velocidade média) |
| **Código** | B = carroceria (o airbag está aqui), C = chassi (ABS, TPMS, direção), U = comunicação entre módulos, P = motor. `-13` no final é o tipo de falha que o módulo informa |
| **Situação** | **Ativo** (falha presente agora), **Armazenado** (confirmado), **Pendente**, **Histórico** (aconteceu e já não está) |
| **Luz** | **acesa** se esse módulo está pedindo para acender a luz dele |

- **A varredura só lê.** Apagar é uma ação separada, módulo por módulo e com confirmação (veja abaixo).
- Os códigos **B1xxx, C1xxx, U1xxx** são do fabricante. Para **Hyundai/Kia** o app traz o significado dos que têm uma fonte pública (boletins da Hyundai e documentos da NHTSA): B1620, B1650, B1346, B1347 e C1312–C1315/C1334. Quando as fontes não coincidem, ele avisa; «indicativo» significa que convém confirmar no manual de serviço. Para os demais, o app não inventa o significado: procure com a sua marca e ano. Você pode acrescentar os seus em `~/.config/vektor-obd/brand_dtcs.json`, por exemplo `{"HYUNDAI": {"B1234": "…"}}`.
- **Hyundai/Kia**: se um módulo não entrega códigos nem na sessão estendida, o app testa também a sessão padrão do KWP2000 (`10 81`, só leitura), usada por vários módulos de carroceria dessas marcas.
- **Luz de pressão dos pneus sem código**: quase sempre é **pressão baixa real** (ou uma mudança forte de temperatura). Meça os quatro pneus frios com um calibrador e calibre na pressão da etiqueta da porta do motorista; a luz apaga depois de rodar alguns minutos.
- **Luz do airbag**: sempre deixa um código no módulo SRS. Não desconecte conectores amarelos nem o volante com a bateria ligada.
- **NÃO LIDO** (em amarelo): o módulo respondeu, mas não entregou os códigos nem com a sessão estendida (`10 03`, que só habilita leituras). **Não** significa «sem falhas». Se uma luz está acesa e o módulo dela aparece assim, é preciso um scanner com o protocolo da marca (para Hyundai/Kia, um compatível com GDS).
- Se um módulo diz «sem códigos», o app pede também a lista completa de códigos com a situação (`19 0A`) para não perder nenhum.
- **Luzes de aviso acesas**: marque as que você vê no painel e clique em **⚡ Analisar com IA**; o copiloto relaciona cada luz com o módulo dela e avisa se esse módulo não pôde ser lido.
- **Copiar detalhe técnico** copia o que foi perguntado a cada módulo e o que ele respondeu. Cada varredura também é salva em `~/.local/share/vektor-obd/module-scans/` (as últimas 30).
- A última varredura também é enviada ao **copiloto de IA** quando você pede uma análise.
- **Incluir MS-CAN**: varre também o barramento de velocidade média (pinos 3 e 11 do conector), onde Ford, Lincoln e Mazda colocam carroceria, portas e painel. Vem marcado nessas marcas. Se o adaptador não aceitar esse barramento, a varredura avisa e continua com o normal. Em Hyundai/Kia quase sempre basta o barramento normal.

**Topologia.** A aba **Topologia** desenha a rede com os módulos que responderam, agrupados por barramento:

![Topologia da rede](img/pt/17-topology.png)

- **Verde**: respondeu e não tem códigos.
- **Vermelho**: tem códigos ativos ou que acendem uma luz de aviso. **Âmbar**: só armazenados, pendentes ou de histórico. O número é a quantidade de códigos.
- **Cinza tracejado**: respondeu mas não entregou os códigos («NÃO LIDO»), ou é um módulo conhecido da sua marca que não respondeu.

É a rede lógica (quem respondeu e por qual barramento), não a fiação real do carro.

**Apagar os códigos de um módulo.** Escolha o módulo na tabela ou na topologia e clique em **Apagar códigos…**. **Reler módulo** lê de novo só esse módulo.

1. O app mostra os códigos que serão apagados e os avisos: se a falha está presente agora, se é o airbag ou se é o motor (também reinicia os monitores).
2. Ao confirmar, envia o apagamento (serviço `14`) só para esse módulo. Se o módulo pedir, antes abre a sessão estendida (`10 03`) ou a do KWP (`10 81`) e, no final, o deixa na sessão normal.
3. Depois lê o módulo de novo. Se um código aparecer de novo na hora, avisa que **a falha continua presente**: apagar só desliga o aviso.

- Faça com o **motor desligado e a chave em ON**: muitos módulos recusam o apagamento com o motor ligado («condições incorretas»).
- **Airbag**: apague só depois de reparar. Com a falha presente, o airbag pode não funcionar numa batida.
- Um módulo **NÃO LIDO** não pode ser apagado: o app não apaga às cegas.
- Fica uma nota em *Conhecimento* e um registro no acompanhamento de *Meu carro*; se o código voltar numa varredura posterior, o app avisa «Voltou depois de apagado».
- O app **não** faz testes ativos, rotinas, codificação nem programação de módulos. O copiloto de IA também não pode apagar nada.

### 8.2 Perfil de DIDs (dados ao vivo extras)

![Módulos e DIDs](img/pt/05-modules.png)

Lê **dados ao vivo** que não estão no OBD-II padrão: temperatura da transmissão, falhas de ignição por cilindro, nível de combustível do painel etc. **Não serve para as luzes de aviso** (para isso é a seção 8.1).

Cada marca guarda esses dados em endereços e formatos diferentes, então são necessários **perfis** (arquivos YAML/JSON) para o seu modelo. O app traz perfis só para o simulador: com o seu carro real, a tabela fica vazia e diz «Nenhum perfil se aplica» até você criar um.

- **Perfil**: *Automático* escolhe o que corresponde ao seu VIN; você também pode escolher um.
- **Amostrar com a sessão**: lê esses dados nos intervalos da telemetria normal.
- **Ler agora**: leitura única.
- A tabela mostra valor, unidade, faixa esperada e situação. **NÃO DISPONÍVEL** indica que o módulo recusou a requisição ou não respondeu.
- **Console de leitura**: envia uma requisição manual a um módulo. Só permite leituras (serviços 01, 09, 18, 19, 21 e 22).

Para criar um perfil, copie `profiles/templates/plantilla-uds.yaml` e siga a seção *«Perfil de DIDs: ejemplo completo»* do README.

---

## 9. Monitor CAN

![Monitor CAN](img/pt/06-can.png)

**Ctrl+6**. Escuta o tráfego do barramento CAN sem enviar nada. É útil para diagnosticar falhas de comunicação (códigos U).

- **Filtro**: vazio = barramento todo, ou uma lista de IDs.
- **Iniciar captura / Parar**, com duração máxima e tamanho do buffer.
- Indicadores: quadros, taxa, IDs únicos e **BUFFER FULL** (o adaptador não conseguiu enviar tudo).
- A tabela de IDs mostra período, jitter e intervalos máximos. Um ID que para de chegar ou fica irregular aponta para o módulo que o envia.
- **Salvar no SQLite**, **Exportar CSV** ou **candump**. Com **Anexar o resumo da última captura…** a próxima consulta à IA inclui esta captura.

---

## 10. Conhecimento do veículo

![Conhecimento](img/pt/07-knowledge.png)

**Ctrl+7**. É o seu diário técnico por carro: medições com data (compressão, pressão de combustível, vácuo), reparos feitos, procedimentos, pinagens e boletins.

- **Nova**: escolha o tipo, o título e, se for uma medição, o valor e a unidade. O escopo pode ser **Só este VIN** ou toda a família do modelo.
- **Fixar** faz a nota ir sempre junto com a análise de IA. Com **Anexar notas relevantes…** vão também as que coincidem com os códigos atuais.
- **Anexar arquivo…**: os `.txt` e `.md` são indexados para a busca; os PDFs e imagens guardam só o caminho.
- **Buscar** procura em notas, arquivos e boletins.
- **Recalls NHTSA** acrescenta os recalls do seu modelo como notas.

O copiloto cita essas notas («segundo a nota do técnico de 12/05…») e não repete testes que você já registrou com resultado normal.

---

## 11. Automonitoramento (Mode 06)

![Automonitoramento](img/pt/08-monitors.png)

**Ctrl+8**. O computador do carro testa o tempo todo os próprios sistemas (catalisador, sensores de oxigênio, EVAP, falhas de ignição…) e guarda o valor medido com os seus limites. Aqui você vê esses resultados **antes** de a luz de injeção acender.

- **Ler testes**: cada linha mostra o monitor, o valor, o mínimo, o máximo e a **margem**.
  - **✓ Passa**: dentro dos limites.
  - **▲ Perto do limite**: a menos de 10 % do limite; é uma falha incipiente.
  - **✗ Falha**: fora dos limites.
  - **… Não concluído**: o computador ainda não rodou o teste (por exemplo, depois de apagar códigos).
- **Só alertas** filtra falhas e casos perto do limite.
- Cada leitura é salva, então ao escolher um teste você vê o **histórico** e pode saber se está piorando.
- **⚡ Analisar alertas com IA** pede ao copiloto que os explique.

---

## 12. Meu carro: manutenção, bateria, consumo e relatório

![Meu carro](img/pt/16-mi-auto.png)

**Ctrl+9**. O que serve ao dono do carro, numa só tela. Usa o que está salvo no banco de dados; se o carro estiver conectado, também o hodômetro ao vivo.

**📄 Relatório PDF para a oficina** (também em *Estacionado*, ao lado de «Outros módulos…»). Um PDF com:
- o carro e o hodômetro, e se a luz de injeção está acesa;
- os códigos do motor e os dos demais módulos (airbag, ABS, pneus), com o significado quando é conhecido, e os módulos que **não puderam ser lidos**;
- os monitores de emissões, as leituras principais dos últimos minutos (ou da última sessão), o acompanhamento de códigos, o último teste de bateria, o consumo e a manutenção;
- a última conclusão do copiloto de IA, marcada como gerada por IA.

O relatório sai no idioma do app. Se **Anonimizar o VIN** estiver ativado em Configurações, o PDF oculta os 6 últimos caracteres. Ao comprar ou vender um carro, convém desativar para o VIN sair completo.

**Manutenção**. Na primeira vez é criado um plano genérico (óleo a cada 8.000 km ou 6 meses, filtros, rodízio dos pneus, freios, fluido de freio, velas, bateria). Ajuste cada intervalo ao seu manual com **Mudar intervalo…**. Quando fizer um serviço, escolha a linha e clique em **Registrar como feito…** (ou clique duas vezes): são salvos a quilometragem, a data e uma nota. A coluna *Situação* diz «vence em 500 km», «em 40 dias» ou «vencido». Ao conectar o carro, a barra de status avisa o que está vencido ou próximo. Para usar a quilometragem, o hodômetro precisa estar disponível ou calibrado (seção 13); senão, digite os km ao registrar o serviço.

**Acompanhamento de códigos**. Cada conexão, **Reler**, limpeza e varredura de módulos é salva como uma revisão. O app avisa quando:
- aparece um **código novo** em relação à revisão anterior;
- um código **voltou depois de apagado**: a falha não foi resolvida, apagar só desligou o aviso;
- um monitor de emissões **não conclui** depois de 3 revisões ou de 150 km desde a limpeza (não passaria na inspeção);
- a luz de injeção **acendeu**.

**Bateria e carga**. **Iniciar teste guiado…** (com o adaptador conectado) mede 4 passos; cada um começa quando você clica em **Medir**:

| Passo | Como | Bom |
|---|---|---|
| 1. Repouso | Motor desligado, ignição ON, sem luzes. Ideal: o carro parado há mais de 1 h | 12,4 V ou mais |
| 2. Partida | Clique em **Medir** e dê a partida nos próximos 10 s | Não cai abaixo de 10 V |
| 3. Marcha lenta | Motor ligado sem acelerar, com luzes e A/C | 13,4–15 V |
| 4. 2000 rpm | Motor mantido em ~2000 rpm, estacionado | 13,4–15 V |

Se um passo for medido em condições erradas (por exemplo, «repouso» com o motor ligado), o app não o avalia e pede para repetir. Os Hyundai/Kia têm um **alternador inteligente** que às vezes carrega só 12,8–13,2 V de propósito; por isso, nessas marcas, essa faixa aparece como «a verificar» com luzes e A/C, não como falha. O adaptador mede no conector OBD e pode marcar alguns décimos a menos que um multímetro nos bornes.

**Consumo por viagem**. Calcula os km/L de cada sessão **gravada** de pelo menos 1 km. O método depende do que o carro informa:
1. consumo da ECU (PID 015E), o mais direto;
2. fluxo de ar (MAF);
3. se não houver nenhum dos dois, como no Elantra 2016, é **estimado** pela pressão do coletor (MAP), as rpm e a cilindrada. Serve para comparar viagens (±15 %), não como valor exato.

Cada viagem é classificada como cidade, estrada ou mista. Com 4 viagens ou mais, o app compara a última com a mediana das anteriores do mesmo tipo e avisa se ela rendeu 15 % menos ou pior: costuma indicar pneus murchos, termostato, sensores de oxigênio ou freios prendendo.

---

## 13. Configurações

![Configurações](img/pt/09-settings.png)

**Ctrl+0**.

- **Idioma**: Español, Português ou English. Muda a interface, o idioma das respostas do copiloto de IA e o do relatório PDF. Clique em **Reiniciar agora** para aplicar. A linha de comando continua em espanhol; você também pode abrir o app em outro idioma com `VEKTOR_LANG=pt .venv/bin/vektor ui`.
- **Conexão vLinker FS**: porta (ou **Detectar**), velocidade e **Não consultar a NHTSA** para trabalhar sem internet. A lista de portas também inclui os perfis do **simulador**.
- **Copiloto IA**: provedor ativo (Claude, DeepSeek ou Kimi) e a chave de API dele. As chaves ficam no chaveiro seguro do Ubuntu, nunca em arquivos. **Testar** verifica a chave sem gastar tokens.
- **Hodômetro base**: se o seu carro não informa o hodômetro, digite a leitura do painel e clique em **Calibrar pelo painel**; o app estima a partir dali.
- **Privacidade e alertas**: **Anonimizar o VIN** (ativado por padrão, oculta os 6 últimos dígitos para a IA), a janela do snapshot e os limites de alerta.
- **Fila offline**: consultas à IA que ficaram pendentes por falta de rede. **Sincronizar agora** as envia.

---

## 14. Copiloto de IA

O copiloto é um engenheiro de diagnóstico virtual. Responde no idioma escolhido em Configurações, se baseia nos valores medidos (cita números concretos), separa fatos de inferências e propõe **testes físicos** com o resultado esperado.

### 14.1 Pedir um diagnóstico

1. Com o carro conectado (de preferência ligado e quente), clique em **⚡ Capture Snapshot & Ask AI**, ou num dos chips: **Analisar fuel trims**, **Explicar freeze frame**, **Avaliação pré-compra**.
2. O painel mostra o **snapshot anexado**: veículo, janela, amostras, padrão detectado, códigos e tamanho aproximado.

   ![Snapshot anexado](img/pt/10-copilot-snapshot.png)

3. Escreva uma pergunta (opcional) e clique em **Enviar** (ou Ctrl+Enter).

A resposta é um **cartão de diagnóstico**:

- **Resumo**, **gravidade** e se é seguro dirigir.
- **Causas prováveis** com porcentagem, justificativa e evidência medida.
- **Evidências medidas**, **dados faltantes** (e como obtê-los com instrumentos) e **testes físicos** passo a passo.

Depois você pode fazer **perguntas de acompanhamento** no mesmo chat. **Nova** começa outra conversa.

### 14.2 A IA pode pedir para ler o carro (com a sua permissão)

Se falta à IA um dado ao vivo para decidir, **ela pede**, mas nada é executado sem a sua autorização. Aparece este diálogo:

![Diálogo de autorização](img/pt/11-ai-authorization.png)

- Cada leitura mostra o comando, o que é e **o motivo** que a IA deu.
- Marque as que você autoriza e clique em **Executar as marcadas**. **Não autorizar** não executa nem envia nada.
- Os valores lidos aparecem no chat e são enviados à IA como a sua próxima mensagem. A IA responde de novo com eles.

**O que ela pode pedir:** dados ao vivo, freeze frame, códigos, testes Mode 06, tensão, informações do veículo e dados de um módulo específico.

**O que nunca é executado**, mesmo que você marque: apagar códigos, acionar atuadores ou rotinas, gravar em módulos, mudar sessões ou reiniciar módulos, mudar a configuração do adaptador e ler o VIN. Aparecem em vermelho e não podem ser marcados.

Limites: 8 leituras por pedido e 3 rodadas automáticas por pergunta.

### 14.3 Como ler o copiloto

- O **OBDex** diz o que um código significa e o que costuma causá-lo **em geral**; o copiloto ordena as hipóteses conforme os **seus** dados medidos.
- A **NHTSA** (recalls, reclamações, boletins) dá **pistas** sobre o seu modelo, não a causa. O copiloto as cita pelo número (por exemplo, *TSB A18-025*) como «hipótese a verificar» e diz qual teste a confirma ou descarta.
- Um recall ou boletim só se aplica se o seu VIN estiver incluído: verifique em nhtsa.gov/recalls ou com a concessionária.
- Se o copiloto diz que falta um dado decisivo, consiga-o antes de trocar peças.

### 14.4 Sem internet

Se não houver rede, a consulta fica na **fila offline** (aviso âmbar com o número). Quando a conexão voltar, clique em **Sincronizar fila**.

### 14.5 Fotos no chat

Você pode mostrar à IA o que está vendo: uma vela, um vazamento, um conector, o painel, a etiqueta do motor ou a tela do multímetro.

- Clique em **📎 Foto**, **arraste** a imagem sobre o painel do copiloto ou **cole com Ctrl+V** na caixa da pergunta.
- A foto aparece como miniatura acima da caixa e vai com a próxima pergunta (se você não escrever nada, o app pergunta «Analise a foto…»). Clique direito na miniatura para removê-la.
- No chat, cada mensagem mostra suas fotos; clique numa para vê-la grande.
- São aceitos JPEG, PNG e WebP de até 25 MB. O app guarda uma cópia reduzida (lado maior de 1600 px) na pasta do caso e **remove os dados EXIF**, inclusive a localização GPS do celular.
- A IA deve relacionar o que vê com os dados OBD-II reais e dizer se a foto está borrada ou escura, em vez de inventar.
- **Qual IA vê fotos:** Claude sim; Kimi K3 sim; DeepSeek só com um modelo Flash (`deepseek-flash`). Com `deepseek-v4-pro` aparece um aviso: a foto fica salva no caso e a IA responde só com os dados. Sem API key você também pode salvar fotos no caso com **📎 Salvar foto no caso…**.
- Para não gastar tokens, cada pergunta reenvia como imagem só as 6 fotos mais recentes da conversa.

### 14.6 Casos de oficina: salvar e trocar de carro

Cada carro que você atende é um **caso**: reúne as sessões gravadas, o chat com a IA e suas fotos, as notas da oficina e um ponto de controle com os códigos. O caso ativo aparece na barra superior (**Caso #N**).

- Ao conectar um carro, o app abre o caso dele sozinho (ou retoma o último caso aberto desse VIN). Se você conectar **outro** VIN, o caso anterior fica em pausa.
- **Caso #N ▾ → Salvar e trocar de carro…**:

![Salvar e trocar de carro](img/pt/18-case-switch.png)

  1. Escreva a placa, o cliente, o motivo e as notas do caso atual (salvam sozinhos).
  2. Escolha como deixá-lo: **em pausa** ou **resolvido**.
  3. Abra outro caso da lista (busque por número, VIN, placa ou cliente) ou comece um **novo**.
  
  Ao trocar, o app para a leitura do vLinker e a gravação, salva o ponto de controle (códigos, snapshot e conversa) e deixa a tela limpa: nada de um carro se mistura com o outro. Já pode desconectar o adaptador.
- Ao voltar a um caso, o chat aparece como estava, com as fotos, e você pode continuar perguntando.
- **Caso #N ▾ → Casos recentes** troca com um clique. **Placa, cliente e notas do caso…** edita os dados sem trocar.
- Ao abrir o app, ele continua o caso que estava ativo.

---

## 15. Dados de referência: OBDex e NHTSA

O app guarda localmente informações públicas para não depender da internet:

| Fonte | O que é | De onde vem |
|---|---|---|
| **OBDex** | Descrição, sintomas, causas e relações de 9.533 códigos genéricos, e fórmulas dos PIDs | `data/obdex/all.min.json` (incluído) |
| **Recalls NHTSA** | Campanhas de segurança do seu ano/marca/modelo | API pública, guardada por 7 dias |
| **Reclamações NHTSA** | Relatos de donos (filtrados pela relação com os seus códigos) | API pública, guardada por 7 dias |
| **TSBs** | Boletins técnicos e comunicados do fabricante | `data/nhtsa/*.zip` (incluídos, 1995–2024, todas as marcas) |

Tudo é carregado sozinho na primeira vez que você conecta um carro. Para consultar pelo terminal:

```bash
.venv/bin/vektor obdex dtc P0171 P0300
```

```bash
.venv/bin/vektor nhtsa lookup --year 2016 --make hyundai --model elantra --dtc P0171
```

---

## 16. Linha de comando

Tudo o que o app faz também pode ser feito pelo terminal (as mensagens dele estão em espanhol). Alguns comandos úteis (acrescente `--mock suv-v6-maf` para testar sem carro):

| Comando | Para quê |
|---|---|
| `vektor scan` | Identificar o carro e descobrir os sensores dele |
| `vektor dtcs` | Ler códigos, readiness e freeze frame (`--clear` para apagar, com confirmação) |
| `vektor dtcs --modules` | Também os códigos de airbag, ABS, pressão dos pneus e demais módulos (`--full` testa todos os endereços; `--ms-can` também o MS-CAN) |
| `vektor dtcs --clear-module 7D2` | Varre e apaga os códigos de UM módulo, com confirmação, e o lê de novo (`740@MS-CAN` para um do MS-CAN) |
| `vektor monitors --alerts` | Testes Mode 06 com problemas |
| `vektor monitor --mode driving` | Gravar uma sessão |
| `vektor sessions` | Listar sessões |
| `vektor sessions --delete 3 5-7` | Excluir sessões (pede confirmação) |
| `vektor analyze --session last` | Diagnóstico de IA da última sessão |
| `vektor chat --session last --obd` | Conversar com a IA; com `--obd` ela pode pedir leituras (pergunta a você sobre cada uma) |
| `vektor chat --image foto.jpg "Esta vela está boa?"` | Perguntar com uma foto no chat do caso ativo (repita `--image` para várias) |
| `vektor case list` · `case switch 12` · `case switch ABC123` | Casos de oficina: listar, e salvar o ativo e abrir outro (por número, VIN, placa ou cliente) |
| `vektor case save --resuelto` · `case new --placa ABC123` · `case show` · `case photo foto.jpg` | Salvar o caso ativo, começar um novo, vê-lo com o chat, salvar uma foto nele |
| `vektor compare 3 5 --analyze` | Comparar a sessão 3 (antes) com a 5 (depois); `--analyze` pede a opinião da IA |
| `vektor obdex dtc P0420` | Ficha de um código |
| `vektor nhtsa lookup --year … --make … --model …` | Recalls, reclamações e boletins |
| `vektor export 5 -o sessao5.csv` | Exportar uma sessão para CSV, JSON ou Markdown |
| `vektor config` | Provedor de IA e chaves de API |
| `vektor report -o relatorio.pdf` | Relatório PDF para a oficina com o que está salvo (`--anonymize` oculta parte do VIN, `--km` o hodômetro) |
| `vektor maintenance` | Qual serviço está na vez e quando (`--done aceite --km 85200`, `--set aceite --every-km 10000 --every-months 12`) |
| `vektor battery` | Teste guiado de bateria e alternador |
| `vektor fuel` | km/L por viagem gravada e tendência |
| `vektor history` | Acompanhamento: códigos novos, os que voltaram e monitores que não concluem |

Qualquer comando aceita `--help`, por exemplo `vektor chat --help`. Em todos, `vektor` é `.venv/bin/vektor` a partir da pasta do projeto. O relatório PDF e as respostas da IA pela linha de comando usam o idioma escolhido em Configurações.

---

## 17. Privacidade: o que vai para a internet

| Destino | O que é enviado | Quando |
|---|---|---|
| vPIC (NHTSA) | O VIN | Só para decodificar um carro novo |
| Recalls e reclamações (NHTSA) | Ano, marca e modelo (**nunca o VIN**) | Na primeira vez por modelo e depois a cada 7 dias |
| Provedor de IA | O snapshot: dados medidos, códigos e VIN **anonimizado** | Só quando você pede uma análise ou faz uma pergunta |
| Provedor de IA | As fotos que você anexa (sem EXIF nem GPS) | Só com a pergunta que as leva, e só se esse modelo vê imagens |

- As chaves de API ficam no chaveiro do Ubuntu.
- Com `--offline` (ou **Não consultar a NHTSA**) a NHTSA não é consultada.
- O banco de dados (sessões, notas, conversas, casos) fica em `~/.local/share/vektor-obd/vektor.db` e as fotos dos casos em `~/.local/share/vektor-obd/cases_media/`; não são enviados a lugar nenhum.

---

## 18. Solução de problemas

| Problema | O que fazer |
|---|---|
| `.venv/bin/vektor: No such file or directory` | Você não está na pasta do projeto: `cd "/home/adavid/Desktop/Vektor OBD/vektor-obd"`, ou use o caminho completo entre aspas |
| A porta não aparece | Verifique o grupo `dialout` e o `brltty` ([seção 1](#1-antes-de-começar)); teste **Detectar** em Configurações ou `vektor ports` |
| «UNABLE TO CONNECT» | Ligue a ignição; verifique se o adaptador está bem encaixado |
| A luz do airbag / ABS / pneus está acesa e «Códigos de falha» está vazio | Normal: essa lista é só do motor. Use **Outros módulos…** ou *Módulos / DIDs* → **Varrer módulos** ([seção 8.1](#81-códigos-de-todos-os-módulos-luzes-de-airbag-abs-pneus)) |
| «Módulos / DIDs» não mostra dados | A tabela de DIDs precisa de um perfil para o seu modelo; as luzes de aviso não precisam ([seção 8](#8-módulos--dids)) |
| Um sensor aparece `N/A` | O seu carro não o informa pelo OBD-II; o copiloto leva isso em conta e propõe como medi-lo |
| O copiloto está desativado | Falta a chave de API do provedor escolhido: **Ir para Configurações** |
| «sem saldo / cota» na IA | A conta do provedor não tem créditos; mude de provedor ou recarregue |
| As leituras da IA dizem «adaptador não conectado» | Conecte o vLinker e pergunte de novo |
| Os trims «não são representativos» | Grave com o motor quente (> 80 °C) e pelo menos uns dois minutos |
| Monitores «Incompleto» depois de apagar códigos | É normal: complete um ciclo de condução (cidade e estrada) |
| Algum texto ainda aparece em espanhol | Dados dos perfis de veículo, a IA simulada e a linha de comando estão em espanhol; as traduções da interface ficam em `src/i18n/catalog.json` |
