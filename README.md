# VRI360

Aplicativo desktop (Python + PySide6) da **VRI Indústria Eletrônica S.A.** para analisar
arquivos Gerber e Drill (Excellon) de clientes e gerar, para o setor comercial:

- número de layers, dimensões X/Y e área da PCI;
- **contagem de COMPONENTES** SMD (Top/Bot) e PTH (Top/Bot) — pela **BOM opcional** (part numbers),
  pelo Pick & Place do cliente (exata) ou por estimativa geométrica (pads + furos + serigrafia) —
  além de pads e furos;
- **altura da caixa pela BOM**: componente mais alto de cada lado + espessura da PCI;
- **tempos de montagem** com as máquinas da VRI (IPC-1720A): impressoras EKRA E1/X3 e Larese, pick & place
  Samsung CP743ME, Fuji AIM, Mydata MY100LXe-10 e MannCorp, fornos Heller 1809EXL e Vitronics MR1243+,
  solda PTH por onda (Delta 5 / Nousstar), seletiva (ACE KISS101), refusão pin-in-paste ou manual, AOI
  ALeader; por placa e por lote, com parâmetros editáveis por máquina;
- tabela de furação no padrão **Drill Table do Altium**;
- status de montagem por lado, com os avisos padronizados;
- altura estimada de montagem e **embalagem sugerida (X × Y × Z)**;
- desenhos técnicos (Vista Geral, Montagem TOP, Montagem BOT espelhada, **Dimensional e
  Furação** num único desenho, **Embalagem**) e o **PDF Técnico Consolidado**;
- **desenho de embalagem avulso** (PDF A4 paisagem) para enviar ao fabricante de caixas cotar;
- **orçamento de materiais (aba 7 · Preços)**: preços da BOM nos distribuidores (Mouser, DigiKey,
  Octopart/Nexar e LCSC/China), custo posto no Brasil por origem (EUA x China), estoque da
  VRI no TOTVS Protheus (iguais, outra embalagem e similares compatíveis) abatido do que comprar,
  PCB com preço manual, montagem e margem, com exportação Excel para compras.

**Instaladores Windows/macOS (sem Python no PC do usuário): veja [INSTALADORES.md](INSTALADORES.md).**

## Instalação

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    |    Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
```

O logotipo oficial da VRI já está em `assets/logo_vri.png` (substitua por uma versão em alta resolução, se houver).

## Uso

```bash
python main.py                         # interface gráfica (abre direto na janela principal)
python main.py projeto.zip             # abre já carregando um projeto
python main.py projeto.zip --pdf saida.pdf [--bom lista.xlsx] [--pnp centroide.txt] [--maquina "Mydata MY100"] [--pth-bot] [--no-pth-top] [--layers N] [--height Z]
```

Na interface: clique em **Importar projeto** (ou arraste os arquivos para a janela) e informe o
Gerber/Drill (`.zip`, `.rar`, `.7z` ou pasta) e, se tiver, a **BOM** e o **Pick & Place (centroide)**;
cada documento é validado na hora e a análise só roda ao clicar em **Processar** (sem BOM nem
centroide ela roda do mesmo jeito). Depois confira o tipo de cada
arquivo nos dropdowns, marque o lado de inserção PTH e exporte o PDF. Os campos *Número de Layers*
e *Altura Est. Montagem* são preenchidos automaticamente; ao editá-los ficam amarelos (manual)
e o botão **↺ auto** volta ao valor calculado.

Para gerar projetos de exemplo: `python -m tests.synthetic` (cria a pasta `exemplos/`).

## Estrutura

| Módulo | Responsabilidade |
|---|---|
| `core/extractor.py` | Importa `.zip` (inclusive aninhados, com proteção zip-slip) ou pasta; varredura recursiva; descarta PDF, IPC, relatórios `.txt` não-Excellon etc. pelo conteúdo |
| `core/classifier.py` | Classifica camadas por extensão Altium, atributo Gerber X2 e palavras-chave (KiCad, Eagle, OrCAD…); separa Drill PTH/NPTH/misto; conta layers |
| `core/parsers.py` | Parsers próprios de Gerber RS-274X/X2 (aberturas, macros AM, arcos, regiões) e Excellon (LZ/TZ, `FILE_FORMAT`, INCH/METRIC, plating por ferramenta) |
| `core/analyzer.py` | Regras de negócio: contagens, status de montagem, altura e embalagem |
| `core/geometry.py` | Reconstrói o polígono do contorno, detecta o formato e define as cotas |
| `core/pnp.py` | Leitura de Pick & Place (Altium, KiCad, Eagle, CSV) |
| `core/bom.py` | BOM opcional: leitura (xlsx/xls/csv/txt), classificação SMD/PTH/mecânico/DNP, lado e altura |
| `core/components.py` | Contagem de componentes SMD/PTH (Pick & Place ou estimativa geométrica + serigrafia) |
| `core/timing.py` | Tempos com as máquinas da IPC-1720A (impressoras, pick & place, fornos, AOI, solda PTH por onda/seletiva/refusão/manual); parâmetros em `~/.vri_gerberquote/tempos.json` |
| `core/packaging.py` | Especificação da caixa (FEFCO, material, quantidade, medidas internas, planificação) |
| `render/gerber_renderer.py` | Desenhos da placa (Matplotlib/Agg) usados na tela e no PDF |
| `render/package_renderer.py` | Desenho de embalagem (isométrico, vista superior, corte, planificação, especificação) |
| `export/pdf_generator.py` | PDF técnico consolidado e PDF avulso de embalagem (ReportLab) |
| `packaging/` + `.github/workflows/` | Build dos instaladores Windows (Inno Setup) e macOS (DMG) |
| `ui/main_window.py` | Interface PySide6 (processamento em segundo plano) |
| `ui/bom_dialog.py` | Janela de revisão da BOM (tecnologia, lado e altura por item) |
| `ui/import_dialog.py` | Janela de importação: Gerber + BOM + centroide, validação e botão Processar |
| `core/pricing.py` | Orçamento de materiais: provedores Mouser/DigiKey/Nexar, cache, escolha da oferta, custo posto no Brasil, Excel |
| `core/erp.py` | Estoque VRI (TOTVS Protheus): planilha exportada ou SB1/SB2/SA5 via ODBC; saldo disponível; reserva do saldo por item da BOM |
| `core/bom_protheus.py` | Estrutura do Protheus como BOM (designadores do Comentário, part numbers do Texto Engenharia, estruturas alternativas) |
| `core/reconcile.py` | Contagem cruzando BOM + centroide + Gerber (não montados, footprints alternativos, conferência de furos/pads) |
| `core/pack_catalog.py` | Saco bolha antiestático e caixa de papelão sugeridos do cadastro VRI (ou medida a comprar) |
| `core/similar.py` | Equivalência de componentes: mesmo PN, outra embalagem e similar mecanicamente compatível (passivos) |
| `core/processes.py` | Conformal coating (fórmula da planilha da VRI), teste, burn-in e run-in |
| `core/pcb_quote.py` | Cotação da PCB nua nos fabricantes (PCBWay e JLCPCB, APIs de parceiro) |
| `core/lifecycle.py` | Ciclo de vida do componente (ativo, NRND, fim de vida, obsoleto) pelos status dos distribuidores |
| `core/users.py` | Usuários: cadastro, código por e-mail, liberação pelo TI, perfis, login, troca de senha |
| `core/mailer.py` | Envio de e-mail (SMTP) dos códigos de confirmação |
| `core/datastore.py` | Banco SQLite local (ou na pasta da rede): usuários, clientes, projetos e orçamentos |
| `core/projects.py` | Clientes, projetos e orçamentos salvos (arquivos de entrada, parâmetros, planilha, resumo) |
| `ui/login_dialog.py` | Telas de login, cadastro, código, esqueci a senha e e-mail de envio |
| `ui/admin_dialog.py` | Administração de usuários (TI) |
| `ui/start_dialog.py` | Tela inicial: clientes, projetos, último orçamento, novo orçamento |
| `core/crashlog.py` | Registro de erros em `~/.vri_gerberquote/erros.log` (sem chaves de API) |
| `core/ncm.py` | NCM do produto e da PCB: IPI (TIPI) e II de referência, cadastro próprio em `ncm.json` |
| `core/taxes.py` | Tributos da importação (créditos) e formação do preço pela MCL (ICMS-PR, PIS/COFINS ou CBS/IBS, IPI) |
| `core/shipping.py` | Expedição do lote: colmeia com andares ou caixa individual + master, peso e materiais |
| `render/shipping_renderer.py` | Desenho da expedição (vista superior e corte da colmeia ou da master) |
| `ui/packaging_tab.py` | Aba 5 · Embalagem: caixa individual, caixas cadastradas e expedição do lote (parâmetros, resultado, materiais, desenhos) |
| `core/box_catalog.py` | Cadastro das caixas da VRI (Protheus + manual): medidas, uso, produto da caixa dedicada |
| `ui/box_catalog_dialog.py` | Janela "Caixas cadastradas" (incluir, excluir, alterar, buscar no Protheus) |
| `ui/pricing_tab.py` | Aba 7 · Preços (logins, importação EUA/China, estoque Protheus, PCB, montagem, tabela e totais) |
| `tests/` | Gerador de projetos sintéticos Altium + suíte `pytest` |

## Regras implementadas

**Montagem** — SMD é identificado pelos pads da camada Paste (flashes + regiões); PTH pelos furos
metalizados do Drill, aplicados aos lados marcados nos checkboxes.

| Situação do lado | Desenho | Aviso |
|---|---|---|
| Sem SMD e sem PTH | **omitido** | `LADO X: SEM MONTAGEM` |
| Só SMD | gerado | `LADO X: SEM MONTAGEM PTH (APENAS SMD)` |
| Só PTH | gerado | `LADO X: SEM MONTAGEM SMD (APENAS PTH)` |
| SMD + PTH | gerado | `LADO X: MONTAGEM SMD + PTH` |

**Cotas (Dimensional e Furação)** — placa retangular ou quadrada (inclusive com cantos
arredondados): cotas pelos lados X e Y. Placa em L ou outro formato: cotas pelos **lados de maior
comprimento** (maior lado horizontal, maior lado vertical e maior lado inclinado, se for o maior de
todos). Se o maior lado reto não alcança o envelope (formato T, trapézio, placa redonda), a cota
**total máxima** é acrescentada numa segunda linha, pois é ela que dimensiona a embalagem. O mesmo
desenho traz os furos por broca (PTH, via, NPTH) e a tabela de brocas.

**Embalagem** — medidas **internas** C × L × A (C sempre a maior), arredondadas para cima.
Modelos: FEFCO 0201 (caixa normal, com planificação de referência) ou FEFCO 0427 (maleta corte e
vinco; faca a cargo do fabricante). Material e quantidade selecionáveis na tela.

**Componentes (não pads)** — um resistor tem 2 pads e é 1 componente. Com o arquivo **Pick & Place**
no pacote (Altium `Pick Place for <proj>.txt`, KiCad `.pos`/`-pos.csv`, Eagle `.mnt/.mnb`) a contagem
é exata por designador (fiduciais e furos de fixação são excluídos). Sem ele, os pads de Paste e os
furos PTH são agrupados por padrão de encapsulamento (pares de passivos, fileiras de CI, SOIC/QFP/QFN
com pad térmico, SOT-23, BGA, DIP, barras de pinos, axiais/radiais, bornes) e os contornos fechados da
serigrafia unem grupos do mesmo corpo. Para PTH, o **contorno do componente na serigrafia** é a
referência principal: furos dentro do mesmo contorno fechado formam 1 componente (conectores
empilhados ou encostados, radiais lado a lado e cristais ficam separados corretamente); furos dentro
do contorno de um SMD ou sem contorno e sem padrão de pinos são tratados como furos de passagem.
Corpos desenhados ENTRE os terminais (chaves tácteis, buzzers, LEDs) pegam os furos logo em volta do
contorno; sem contorno, 4 furos em retângulo de 3–13 mm formam uma chave táctil.

**Regra obrigatória para PTH (v1.4)** — só é componente o que tem **serigrafia** (forma física do corpo
e posição de montagem). Furos em fileira ou em retângulo sem corpo desenhado em volta, furos entre
pads SMD (vias térmicas/de escape) e furos metalizados **sem abertura na máscara de solda** (vias
cobertas, *tented*) nunca contam como PTH, qualquer que seja o "Ø máx. de via" da tela. Sem nenhuma
serigrafia no pacote, vale só a geometria (com aviso).

**Padrões de serigrafia reconhecidos (v1.5)** — *contorno externo*: transformadores e indutores com
uma moldura por fileira de pinos (ou divisórias entre terminais) dentro de um contorno maior contam
como 1 componente (as baias ocupam menos de 60 % do contorno; conectores encostados continuam
separados); *desenho entre dois furos*: resistor montado em pé (círculo sobre um terminal + traço até
o outro), capacitor em cápsula com furos nas pontas e corpo de diodo/resistor axial entre os
terminais formam 1 componente de 2 terminais, mesmo com vizinhos próximos; *contorno aberto*:
conector de borda desenhado com vão ou como colchetes "[ ]" frente a frente agrupa os furos de
dentro (passo irregular aceito). No SMD, a mesma regra de colchetes une pads de um indutor de 4 pads,
e aba grande + 2/3 terminais alinhados (DPAK, D2PAK, SOT-223) formam 1 regulador.

**BOM opcional (v1.4)** — botão *Carregar BOM…* (seção 5 do painel) ou `--bom` na linha de comando;
uma BOM dentro do .zip (nome com "BOM", "Bill of Materials", "Lista de materiais") é carregada
sozinha. Formatos: Excel `.xlsx`/`.xls`, CSV (`,` `;` tab) e TXT; cabeçalho reconhecido em qualquer
linha (Altium, KiCad, Eagle, OrCAD ou planilha própria em português). Faixas de designadores
(`R1-R5`, `R1 a R5`, `C10..C12`) são expandidas. Cada linha é classificada em **SMD / PTH /
Mecânico / Não montar** pelo footprint, pela descrição e pelo prefixo do part number (Murata GRM,
Yageo RC, Vishay CRCW, BC817, 1N4148W... = SMD; 1N400x, BC547, TO-220, HC-49/U, barras de pinos,
bornes... = PTH); DNP, quantidade 0, fiduciais, furos de fixação e a própria PCI ficam fora;
parafusos, espaçadores e dissipadores são "Mecânico". Itens sem indicação clara ficam em amarelo
na janela **Revisar** para o orçamentista confirmar. **O resumo e os tempos seguem sempre os
desenhos** (Gerber ou centroide); a BOM aparece como linha de *Conferência BOM* (verde quando confere,
vermelha quando diverge) e define a altura da caixa. Só com a opção **"Usar contagem da BOM"**
marcada (desligada por padrão) a contagem, os tipos de alimentador e os tempos passam a vir da BOM.
Se a revisão no nome da BOM (ex.: `REV11`) for diferente da dos Gerbers (`REV07`), aparece um
alerta. O PDF traz a conferência BOM × Gerber e a tabela da BOM. Lado de montagem: coluna Layer/Lado da BOM →
Pick & Place → casamento com os componentes do Gerber pelo número de terminais (casos ambíguos
marcados com `*`). Altura (Z) = 1,6 mm + componente mais alto do TOP + do BOT (coluna de altura da
BOM, medida na descrição como `6,3x11mm` / `6x6x5mm`, ou tabela de encapsulamentos); componentes
com lado incerto entram nos dois lados (pior caso). Dissipadores listados na BOM (mesmo como item
mecânico) entram na altura pelo lado do componente que refrigeram ("85X70 MM" = comprimento x altura);
eletrolíticos sem medidas na descrição têm a altura estimada pela capacitância × tensão.

**Formatos de BOM com cabeçalho de empresa (v1.6.2)** — título e dados da placa antes do cabeçalho,
part number em "Código Fab. [1]" (preferido ao [2]/[3]), código interno ignorado, linhas de
acessórios que repetem os designadores de um componente (dissipador, suporte, parafusos, isoladores,
porcas) viram "Mecânico" sem contar de novo, notas no rodapé ignoradas e "CONECTOR PCI" /
"POTENCIÔMETRO PCI" não são confundidos com a placa.

**SMD pela serigrafia (footprint analisado como um todo)** — aberturas de pasta sobre o mesmo pad
de cobre (ou partes de um pad dividido) viram um único pad; pads dentro do mesmo contorno fechado de
corpo, ou ligados ao mesmo desenho de serigrafia (colchete de SOT, "H" de LED, "∩" de diodo,
contorno longo de display), formam um componente; caixas com 1 só pad não contam como corpo. Nos
demais, a serigrafia desempata: pads separados por traços de dois desenhos diferentes ("] [" de
resistores vizinhos) nunca são unidos. Footprints com pads SMD e furos PTH no mesmo lugar são
contados nos dois e sinalizados como "duas opções de montagem".

**Importação de .zip, .rar e .7z** (o .rar/.7z usa o `tar` que já vem no Windows 10+ e no macOS).

**Lado de montagem PTH automático** — cada componente PTH vai para o lado onde está a serigrafia do
seu footprint (.GTO = TOP, .GBO = BOT). Os checkboxes "PTH no Top/Bot" são preenchidos sozinhos;
se o orçamentista alterar, o lado fica confirmado manualmente (botão ↺ auto volta à detecção). As caixas tracejadas nas abas de montagem mostram cada
componente para conferência; os totais podem ser corrigidos manualmente no painel lateral.
Furos PTH isolados (fixação metalizada, pontos de teste) não contam como componente.

**Tempos** — SMD por lado: *takt* da linha = maior entre impressão de pasta, pick & place
(componentes × tempo efetivo por categoria + manuseio) e forno (comprimento da placa + espaço ÷
velocidade da esteira), + inspeção; setup por lote = programa + feeders (tipos de componente) +
primeira peça. PTH: componentes × (preparo + inserção + inspeção) + juntas × (solda manual + corte)
+ manuseio; setup por lote. Os valores padrão são referências iniciais: calibre com os tempos reais.

**Máquina SMD (v1.6)** — seletor no painel (seção 6) ou `--maquina` na linha de comando: **Fuji AIM**
ou **Mydata MY100**. Cada máquina guarda seus próprios tempos de colocação (chip, SOT, CI),
manuseio + fiduciais e setup (programa, por alimentador, primeira peça); impressora de pasta, forno,
inspeção e PTH são comuns à linha. Trocar a máquina recalcula na hora e a última escolhida fica
salva. Padrões iniciais da MY100 com base na MY100LX (15.000 cph nominais; 13.500 cph IPC 9850),
convertidos para tempo EFETIVO de alto mix: chip 0,60 s, SOT 0,95 s, CI 3,5 s, manuseio 25 s/lado,
2 min por alimentador. Calibre em *Parâmetros de tempo* (escolha a máquina no topo da janela).

**Furos PTH no resumo (v1.6)** — "comp." conta só os furos que pertencem a um componente PTH (os
mesmos marcados em verde nos desenhos de montagem); furos metalizados sem componente (fixação,
teste, passagem) aparecem à parte como "sem comp.".

**Altura Z** — sem BOM: placa nua 10 mm · SMD 1 lado 15 mm · SMD 2 lados 20 mm · PTH 1 lado 25 mm ·
PTH + componentes no lado oposto 30 mm. Com BOM: 1,6 mm + componente mais alto de cada lado. **Embalagem** = (X + 20) × (Y + 20) × (Z + 10) mm.

**Orçamento de materiais — aba 7 · Preços (v1.7)** — aba própria, separada da análise técnica (lê a
BOM, o lote da seção 6 e os tempos). *Logins*: Mouser (chave da Search API, conta My Mouser), DigiKey
(Client ID/Secret do portal developer.digikey.com, preço em US$ com entrega nos EUA e "MyPricing" da
conta), Octopart/Nexar (Client ID/Secret; traz Avnet, Arrow, Newark, TTI, Future...). Cada login a mais
soma ofertas; ficam só no computador (`~/.vri_gerberquote/credenciais.json`). Avnet direta: depende da
liberação da conta no portal da Avnet (até lá, os preços dela chegam pela Octopart). *Busca*: part
number principal primeiro e os alternativos ("Código Fab. [2]/[3]") só quando o principal não tem
estoque; "*" no fim = qualquer sufixo; se a busca exata não achar (grafia diferente, ex.: "-2-5" x
"-2.5"), tenta "começa com" e compara sem traços/pontos. Ritmo respeitando o limite de cada
distribuidor (Mouser: até 30 consultas/min e 1.000/dia, ~2,1 s entre consultas); se o distribuidor
recusar no meio da busca, espera 1 min e continua; o que não puder ser consultado fica "não consultado"
e é completado ao buscar de novo (cache de 24 h). *Escolha por item*: quantidade = qtd/placa × lote + perda (SMD
com mínimo de 5 peças), respeitando lote mínimo e múltiplo; vence o menor custo total **com estoque**;
**distribuidores da Europa só em último caso**; sem estoque em ninguém, o de maior estoque (marcado em
amarelo). Itens sem part number (trafos, jumpers, dissipadores, parafusos) e qualquer item podem ter
**preço manual** (US$) na própria tabela. *PCB*: preço por placa e ferramental por lote, em R$
(cotada no Brasil) ou US$ (exterior, entra no kit importado). *Custo posto no Brasil*: (material +
PCB importada + frete do kit) + seguro → CIF × câmbio + impostos/despesas de importação (% sobre CIF,
editável) + despachante. *Montagem*: tempos da aba 6 × custo-hora SMD/PTH (opcional). *Preço* =
custo × (1 + margem). *Excel*: aba "Materiais" (item, distribuidor, código, quantidade de compra,
preço, prazo, link) e "Resumo".

**v1.8 — China (LCSC), origem e estoque Protheus.** *LCSC*: API de parceiros (key + secret pedidos em
lcsc.com/agent; assinatura sha1 de key, nonce, secret e timestamp; busca exata e, se não achar,
aproximada). *Origem* de cada oferta: **Importado EUA**, **Importado China** (LCSC ou vendedor
CN/HK) ou Europa. Cada rota tem frete, seguro, impostos (% sobre CIF) e despesas próprios; a China
pode ir direto ao Brasil ou passar pela Flórida e seguir no kit. A escolha é pelo **custo posto** (preço
× seguro × impostos × câmbio da rota), e a remessa da China só é aberta se a economia pagar o frete e
as despesas fixas dela (senão os itens voltam para os EUA, com aviso); se só a China tem estoque, usa
a China. *Estoque VRI*: planilha exportada do Protheus (colunas reconhecidas por B1_COD, B1_DESC,
B2_QATU, B2_RESERVA, B2_QEMP, B2_LOCAL, A5_CODPRF ou por títulos como "Código", "Descrição", "Saldo
Atual", "Part Number") ou leitura direta do banco via ODBC (somente leitura; SB1 + SB2 agregado por
produto, filtro de filial e armazéns, part number num campo do SB1 informado pelo usuário e/ou no
SA5). Saldo disponível = B2_QATU − B2_RESERVA − B2_QEMP. *Equivalência* (sempre mecânica primeiro):
1) mesmo part number; 2) mesmo PN com outra embalagem/acabamento (R/T de rolo, /NOPB, PBF, -TR, ,215;
"*" da BOM = qualquer sufixo), recusado se o encapsulamento da descrição for diferente (ex.: LM358*
SOIC8 não aceita LM358N DIP8); 3) similar, **só passivos**: mesmo tipo e encapsulamento (PTH: mesmo
passo), mesmo valor (Ω, F, H), tensão/potência/corrente igual ou maior, tolerância igual ou melhor,
dielétrico igual ou superior (C0G > X7R > X5R > Y5V); CIs e semicondutores só pelo part number. Similar
sai marcado "confirmar com a engenharia" (opção de não abater). O mesmo saldo não é usado em dois
itens. A tabela e o Excel mostram código VRI, correspondência, saldo, quanto sai do estoque e quanto
**comprar** (desde a v1.9 todo item é cotado na quantidade total; o estoque só reduz a lista de compra).
Excel: "Materiais", "Compra EUA", "Compra China", "Estoque VRI" e "Resumo" por origem.

**v1.8.1 — planilha de cadastro (sem saldo), com qualquer nome de arquivo.** Aceita a consulta
"Textos dos Produtos": código VRI na coluna **Produto**, part numbers no **Texto Engenharia** (um por
linha, com o fabricante) e em **Referência 1/2/3**; descrição em **Descrição**. Produtos "Fabricado"/
"Fantasma" e inativos são ignorados; códigos "#N/D" descartados. Sem coluna de saldo a planilha vira
**cadastro**: a cotação mostra os códigos VRI equivalentes, mas nada é abatido da compra. O Excel de
compras traz as colunas **"Código VRI (mesmo PN)"** (PN igual ou outra embalagem) e **"Código VRI
(similar)"** (passivo compatível), com todos os códigos encontrados, e a aba "Códigos VRI". Regras
extras: o encapsulamento é conferido também no PN igual (um "1N4007 SMD SOD80" não serve para o
1N4007 DO-41 da BOM); vale o primeiro encapsulamento citado no texto (nomes de fabricante como "SMC"
no fim da lista não confundem); um cadastro que só tem o PN numa coluna de Referência, sem ele na
descrição nem no texto de engenharia, é descartado quando há outro em que o PN aparece na descrição.

**v1.8.2 — embalagem do cadastro VRI e rota EUA.** Com a planilha do Protheus carregada na aba 7 (ela é
recarregada sozinha ao abrir o programa), o painel de resumo, o PDF técnico e o PDF de embalagem sugerem
o **saco bolha antiestático** e a **caixa de papelão** cadastrados. Sacos: itens "SACO BOLHA ANTI-ESTÁTICO",
"EMBALAGEM BOLHA BLINDADA/METALIZADA" com medidas na descrição (15X18CM, 300MM X 400MM, 0,30 X 0,21 m);
cabe se largura ≥ lado menor + Z + 10 mm e comprimento ≥ lado maior + Z/2 + 25 mm; vence o menor, e no
mesmo tamanho o saco bolha antiestático padrão (VC9006x). Caixas: "CAIXA DE PAPELÃO" com 3 medidas
(também "Comp. 33cm; Larg. 27cm; Alt. 18cm"); precisa conter as medidas internas da regra de embalagem
em qualquer orientação; vence a de menor volume, genéricas (VRI Nº...) antes das cadastradas para outro
produto. Divisórias, tampas, suportes e bobinas são ignorados. Sem item que sirva, ou com folga maior
que 2,5× (área/volume), indica a **medida a comprar** (saco arredondado a 10 mm; caixa, medidas
internas, a 5 mm). *Rota*: a compra é feita pela empresa na Flórida (Orlando); "Compra EUA (Miami)"
virou **"Compra EUA"**, e a aba 7 tem **Saída dos EUA** (a definir / Orlando MCO / Miami MIA / marítimo)
e **Chegada no Brasil** (Viracopos, Guarulhos, Galeão, Santos), impressos no Excel.

**v1.9 — estrutura do Protheus como BOM e contagem cruzada BOM + centroide + Gerber.**
*Estrutura*: a "Consulta das Estruturas" do Protheus é aceita como BOM (qualquer nome de arquivo):
código VRI (Filho), quantidade, **Posição Desenho** (SMD/PTH), designadores no **Comentário** (formatos
escritos à mão: "Q26 À 70", "ci1 à 19, 28", "RR2(A~H)", "RR3G~H", "D51,51a", "MP NIVAUX",
"RJTG1 à RJTG4"; "CONF. LISTA" = conta pela quantidade) e part numbers do **Texto Engenharia** (uma
linha por fabricante; o 1º é o principal, os demais alternativos). P.C.I. fica fora (orçada à parte);
embalagem, selo e formulário entram como material sem posição. Com várias estruturas na planilha
(alternativas, protótipo), vale a de maior coincidência com o centroide; a troca é feita em
"Revisar BOM". *Contagem*: com BOM e centroide, a **tecnologia vem da BOM e a posição do centroide**;
posições do centroide fora da BOM = não montadas (listadas); designador repetido com outra
tecnologia = footprint alternativo; designador digitado errado na BOM (ex.: CBP8 → BP8) é associado e
avisado; designador da BOM sem posição conta sem desenho; PTH sem furo ou SMD sem pad por perto no
Gerber vira aviso. Os furos de cada PTH são os grupos que a serigrafia reconhece como corpo de
componente (furos soltos continuam "sem componente"). Centroide: fiduciais (FD-), furos (FUROM),
PADVIA, pontos de teste (PTESTE) e footprints sem designador são ignorados. *Cotação*: **todo item é
cotado na quantidade total do lote, mesmo com estoque** (o material é cobrado na venda); "Comprar"
mostra só o que falta e as abas "Compra EUA/China" usam essa quantidade. O código VRI da estrutura vai
na coluna "Código VRI (mesmo PN)". *Embalagem*: se a estrutura já tem saco bolha/caixa do cadastro
(ex.: 14261XA078, VC90035 "C44XL28X11,5A"), eles são os sugeridos.

**v1.9.1 — altura pelo part number (datasheet).** A altura de cada item da BOM agora vem, nesta ordem:
(1) base de alturas por part number / código VRI (`~/.vri_gerberquote/alturas.json`): o que o
orçamentista digitou em "Revisar BOM" (fica guardado para as próximas placas) e o que DigiKey,
Octopart/Nexar e Mouser informam na busca de preços ("Height - Seated (Max)", "Height"); (2) séries
conferidas no datasheet (Omron MY2/MY4 36,06 mm, G5V-2 11,5 mm, G5V-1 10 mm, TDK/EPCOS B41821 4700 µF
25 V 31,5 mm e 220 µF 100 V 25 mm, Panasonic ECA-1EM472 31,5 mm); (3) medidas no texto de engenharia
("CANECA 12,5x25", "(16X31,5)", "12MM*12MM*5,4MM"); (4) estimativa, marcada **ESTIMADA** e listada
nas observações para confirmar. Com vários fabricantes na linha vale a **maior** altura conhecida (pior
caso). Tântalo SMD pelo case (A 1,8 / B 2,1 / C 2,8 / D 3,1 / E 4,3 mm); eletrolítico SMD pela tabela
V-chip.

**v1.9.2 — tela "Sobre".** Clicar no logo da VRI (topo do painel lateral) abre os créditos
("Desenvolvido por Eng. Gustavo Ventura de Oliveira") com uma animação desenhada no próprio programa
(`ui/about_dialog.py`, sem arquivo de vídeo): um herói original com o uniforme azul da VRI e capa
dourada chega voando visto de lado, pousa de cabeça baixa e braços cruzados e ergue a cabeça com o rosto
do desenvolvedor (`assets/dev_face.png`). Botão "Ver de novo".

**v1.9.3 — animação "Sobre" refeita, em estilo cinematográfico.**
- **Abertura:** a câmera acompanha o herói voando entre os prédios ao entardecer, com paralaxe em 3 planos, nuvens passando, rastro de movimento, linhas de velocidade, capa e cabelo ao vento.
- **Transição:** corte com clarão; ele desce, pousa e vai erguendo a cabeça aos poucos (cerca de 3 s).
- **Rosto:** o rosto foi recortado de novo, sem o "capacete". O cabelo da foto ondula ao vento: forte no pouso, depois vira uma brisa.
- **Acabamento:** barras de cinema e granulação de filme.
- **Duração:** 11,5 s.

**v1.9.4 — PTH pelo corpo da serigrafia e desenho de montagem igual à placa.**
- **Furos de cada PTH (com centroide):** os terminais são os furos dentro do contorno fechado da serigrafia que contém o centro do componente. Os corpos menores são resolvidos primeiro, para não pegar furos do vizinho.
- **Axiais e sem contorno:** resistores e diodos axiais, cujo corpo fica entre os furos, pegam os pares de furos simétricos em relação ao centro; as barras de pinos sem contorno, também. Sem simetria, valem os furos mais próximos desse centro do que de qualquer outro PTH.
- **Vias:** os furos pequenos dentro do corpo (vias de potência de 0,7–0,76 mm entre os pinos de relés e conectores) deixam de contar como terminal.
- **Outra peça no mesmo contorno:** um grupo de furos de outro diâmetro que pertence a outra peça dentro do mesmo contorno fica de fora.
- **Caixas tracejadas:** passam a seguir o corpo desenhado. Antes, a caixa crescia até o furo mais longe (até 40 mm) e o designador parecia de outro componente.
- **PTH fora da estrutura:** um PTH que está no centroide mas não na estrutura do Protheus, e que tem corpo e furos próprios na serigrafia (resistores de potência, capacitor de filme, jumpers), é contado e listado para incluir na estrutura ou confirmar.
- **Serigrafia no desenho de montagem:** sai escura e com o traço real, como na placa, inclusive os designadores. Os rótulos sobrepostos só aparecem quando o projeto não tem serigrafia.

**v1.9.5 — SMD: pads de cada componente pela simetria do footprint e posições fora da estrutura.**
- **Pads de cada SMD (com centroide):** o centro do footprint fica no meio dos pads, então os pads vêm em pares simétricos em relação a ele, com o mesmo tamanho e a mesma orientação. Os pares são distribuídos do mais curto para o mais longo, cada pad uma vez só.
- **Fileiras de CI:** depois do primeiro par, só entram pares encostados no que já é do componente. Assim um resistor numa fileira de resistores iguais não pega pads do vizinho, e um CI não perde pinos para o capacitor ao lado.
- **Pads de sobra:** pads de SOT-23, aba de DPAK/D2PAK e pinos isolados vão para o componente aberto mais próximo. Passivos, LEDs e diodos que já têm o par ficam fechados.
- **Resultado na JV0151:** todos os footprints iguais ficam com o mesmo número de pads (0805 = 2, SOIC-16 = 16, SMDIP-06 = 6, SOT-23 = 3...), e as caixas tracejadas seguem o componente. Antes, um componente podia ficar com pads do vizinho, até 15 mm.
- **SMD fora da estrutura:** um SMD que está no centroide mas não na estrutura do Protheus, e que tem pads de pasta próprios, é contado como montado e listado para incluir na estrutura. Exemplos na JV0151: R277–R282, Q2A, CI64, CI65, D42–D45, C56, R107, R108, CI36, R367, R76, C48, C107, C119, C120, R399...
- **Footprint alternativo:** um footprint no mesmo lugar de um componente já contado não conta, porque só um dos dois é montado. Exemplo: D130, D131 e D129 SMD sob os diodos PTH D14, D40 e D30.

**v1.9.6 — pads de sobra pelo mais próximo primeiro.** Os pads que não formam par simétrico são distribuídos do mais perto de um centro para o mais longe. Assim os 3 pinos de um SOT (D51A, D53) entram antes de um pad solto de footprint alternativo (D129/D131 sob os diodos PTH D30/D40), que antes "travava" o componente com 1 ou 2 pads e fazia a caixa invadir o vizinho (R82). Na JV0151 todos os footprints iguais têm o mesmo número de pads e nenhuma caixa SMD se sobrepõe.

**v1.9.7 — desenhos em alta definição e linha SMD da VRI (EKRA E1 + Heller 1809EXL).**
- **Resolução dos desenhos:** na tela, os desenhos saem a 400 dpi (antes 130), cerca de 4.000 px na largura para uma placa de 410 mm. Com o zoom dá para ler a serigrafia e os designadores. No PDF técnico, 300 dpi (antes 170).
- **Impressora de pasta EKRA E1, semiautomática:** o ciclo por placa é carga e descarga pelo operador (20 s), mais o curso do rodo, mais a separação e o retorno (6 s), mais a limpeza manual do stencil rateada (90 s a cada 10 placas). O curso do rodo é o lado menor da placa mais 40 mm, a 40 mm/s.
- **Setup da impressora:** o setup por lado ganha a montagem do stencil, o alinhamento com a câmera MOPS, a pasta e a placa de teste (25 min).
- **Forno de refusão Heller 1809EXL:** 9 zonas, túnel aquecido de 2,54 m, esteira até 1,88 m/min e PCB de até 558 mm. O takt é o comprimento da placa mais 50 mm, dividido pela velocidade do perfil (padrão 0,70 m/min, cerca de 3,6 min no túnel).
- **Avisos e troca de perfil:** há aviso se a placa for mais larga que a esteira ou se a velocidade passar do máximo. A troca de perfil do forno é opcional, por lote.
- **Calibração:** todos os valores ficam em *Parâmetros de tempo*, em grupos próprios da impressora e do forno, para calibrar com os tempos medidos na fábrica.

**v1.9.8 — processos adicionais na aba 7: conformal coating, teste, burn-in e run-in.**
- **Conformal coating (verniz Dowsil 1-2577 Low VOC 15 kg, pistola 3M 16587):** o custo de material usa a fórmula da planilha de custo de coating da VRI, sem mudanças (`core/processes.py`):
  - % de sólidos após a mistura = razão × sólidos ÷ (1 + razão) (B14);
  - custo do litro da mistura = (razão × US$/L do verniz + US$/L do solvente) ÷ (1 + razão) (B16);
  - custo por placa = custo/L × comprimento × largura × mils × 0,0254 ÷ (1.000.000 × sólidos aplicados) (B26).
- **Entradas do coating:** sólidos do datasheet, US$/L do verniz e do solvente, razão verniz : solvente, espessura em mils (3 por mão, já com os dois lados) e sólidos aplicados.
- **Medidas e resultado do coating:** comprimento e largura vêm do Gerber. A tela mostra os sólidos após a mistura, o custo do litro, o consumo em mL por placa e o custo por placa em US$ e em R$.
- **Teste:** minutos por placa e setup por lote.
- **Burn-in e run-in:** horas por ciclo e placas por ciclo (câmara ou rack).
- **Tempos e custo-hora:** todos os tempos são lançados à mão. Cada processo tem seu custo-hora; com 0, só o tempo aparece. Tudo entra no custo total e no preço.
- **Excel de compras:** traz os processos no Resumo e a aba "Conformal coating", com as mesmas células e fórmulas da planilha original.

**v1.10.0 — orçamento completo do lote: tributos da importação, PCB e stencil sem margem, preço pela MCL e frete.**
- **Processos adicionais no PDF técnico e na aba 6:** conformal coating, teste, burn-in e run-in entram com tempo e consumo de verniz. Cada um tem a própria caixa de seleção na aba 7.
- **PCB nua e stencil:**
  - a PCB nua é cotada com fornecedor nacional ou estrangeiro e repassada sem margem e sem hora SMD/PTH;
  - o stencil é ferramenta, cobrado só no 1º pedido (desmarque nos pedidos seguintes), com 1 por lado com SMD ou a quantidade informada;
  - os dois pagam os tributos da venda.
- **Tributos da importação (`core/taxes.py`):** o kit é consolidado em Orlando e enviado à VRI em Campo Mourão/PR.
  - II = II% × CIF;
  - IPI = IPI% × (CIF + II);
  - PIS-Imp. = 2,10 % e COFINS-Imp. = 9,65 % sobre o CIF;
  - ICMS-PR = 19,5 % "por dentro".
- **O que vira custo:** o que é pago no desembaraço sai do caixa, mas os créditos não são custo: IPI (industrial), PIS/COFINS (Lucro Real) e ICMS. Com os créditos, o custo é o II mais os tributos sem crédito, as despesas e o frete do aeroporto até a fábrica. A escolha EUA × China usa esse custo líquido.
- **Preço de venda pela MCL (markup divisor):** o preço é (custo com MCL) ÷ (1 − Σ% por dentro − MCL) + (PCB + stencil + frete de entrega) ÷ (1 − Σ% por dentro).
  - Por dentro: ICMS (PR 19,5 %; 12 % S/SE; 7 % N/NE/CO e ES; 4 % com conteúdo importado acima de 40 %), PIS 1,65 % e COFINS 7,6 % (Lucro Real), ou PIS/COFINS cumulativos mais IRPJ/CSLL presumidos (Lucro Presumido), comissão, despesas fixas e despesas financeiras.
  - Por fora: o IPI pela NCM do produto.
  - Faturamento em 2027: PIS/COFINS são substituídos pela CBS e o IBS é de 0,1 %, ambos por fora, e o IPI vai a zero.
- **Frete de entrega ao cliente:** CIF (entra no preço) ou FOB.
- **"Exportar orçamento":** a planilha abre na aba "Formação de preço", com fórmulas vivas (custos do lote, tributos da venda, MCL, preço, total da nota e conferência que fecha em zero). Ganhou também a aba "Importação", com os tributos do desembaraço e os créditos por rota.

**v1.17.0 — tempos com as máquinas da VRI (IPC-1720A) e solda PTH por onda.**
- **Solda PTH não é mais manual por padrão:** o padrão passa a ser **onda (Vitronics Soltec Delta 5)**. Opções:
  - **Onda — Vitronics Soltec Delta 5** (até 457 mm de largura) ou **Nousstar NS-TW-400LF** (até 350 mm):
    - takt = (comprimento da placa + 100 mm) ÷ esteira (1,0 m/min) + fixação no pallet (15 s);
    - mais retoque manual em 5 % das juntas e corte de terminais;
    - setup de perfil, fluxo e pallet de 20 min por lote;
    - aviso quando o lado da solda tem SMD (pallet seletivo ou seletiva) ou quando a placa é mais larga que a máquina.
  - **Seletiva — ACE KISS101** (até 305 x 305 mm): 3 s por junta + 20 s de carga; programa de 30 min por lote.
  - **Refusão pin-in-paste:** sem tempo de solda por junta quando o lado já passa no forno com o SMD; sem SMD no lado, conta uma passagem no forno. Avisa para conferir se os PTH aguentam o perfil.
  - **Manual** (estações Hakko 936 / Weller WT1): tempo por junta, como antes.
- **Preparo dos terminais:** por padrão nas máquinas de corte e preforma (Omtec MC-5E/MC-7KE/MTC-20, Olamef TP6/R...), com 1 s por componente; à mão continua 4 s.
- **Impressoras de pasta**, cada uma com os seus tempos e a área máxima da placa:
  - EKRA E1 semiautomática (450 x 340 mm);
  - EKRA X3 automática (460 x 460 mm), com carga pela esteira e limpeza automática;
  - Larese, manual (450 x 340 mm).
- **Pick & place:**
  - Samsung CP743ME (457 x 356 mm; 52.000 cph nominais);
  - Fuji AIM (508 x 356 mm);
  - Mydata MY100LXe-10 (508 x 443 mm);
  - MannCorp SMT Place 2000 de bancada (280 x 220 mm; 800 cph).
- **Fornos de refusão:**
  - Heller 1809EXL: placa até 500 mm de largura, pela IPC-1720A;
  - Vitronics Soltec MR1243+: 12 zonas de aquecimento, 457 mm de largura.
  - Cada forno tem esteira, túnel, largura e velocidade máxima próprios.
- **Inspeção SMD:** visual (0,3 s por componente) ou **AOI ALeader ALD-520** off-line (20 s por lado + 0,05 s por componente; área de 430 x 330 mm).
- **Avisos:** a placa maior que a área da impressora, do pick & place, da AOI ou da máquina de solda gera aviso.
- **Tela:**
  - o painel lateral (seção 5) tem os seletores de impressora, pick & place, forno e solda PTH;
  - "Parâmetros de tempo das máquinas" mostra os valores de cada máquina, guardados separadamente.
- **Linha de comando:** `--impressora`, `--forno` e `--solda`, além de `--maquina`.
- **Valores das máquinas novas:** são referências iniciais e devem ser calibrados com os tempos medidos na VRI: CP743ME, X3, Larese, MR1243+, onda, seletiva, preforma e AOI.

**v1.16.0 — tudo de embalagem na aba 5 · Embalagem e cadastro das caixas da VRI.**
- **Aba única:** a aba 8 · Expedição deixou de existir. A aba 5 · Embalagem reúne tudo:
  - à esquerda: a caixa individual (saco bolha e caixa sugeridos, modelo, material, quantidade, PDF para o fabricante, controles que saíram da seção 4 do painel), as caixas cadastradas e os parâmetros da expedição do lote;
  - à direita: o desenho da caixa individual e a expedição do lote.
  - As seções do painel lateral passaram a ser 1 a 5 (BOM = 4, Componentes e tempos = 5).
- **Cadastro de caixas** (`core/box_catalog.py`, `ui/box_catalog_dialog.py`, botão "Caixas cadastradas"):
  - as caixas de papelão da planilha do Protheus (aba 7) entram sozinhas, com as medidas lidas da descrição (`440X410X440`, `C44XL28X11,5A`, `Comp. 33cm; Larg. 27cm; Alt. 18cm`...);
  - incluir caixas que não estão no Protheus, corrigir medidas, definir o uso (qualquer, individual, colmeia, master) e excluir;
  - uma caixa do Protheus excluída não volta ao recarregar a planilha, e as alterações feitas à mão são mantidas;
  - **dedicada ao produto:** vem da descrição (`EMBALAGEM P/ JV0131/151/193/270` → JV0131, JV0151, JV0193, JV0270; `(DC8294G001)`; `(THOR)`) e pode ser editada; vazio = caixa genérica;
  - fica em `~/.vri_gerberquote/caixas.json`.
- **Caixa individual:** a sugestão segue esta ordem:
  1. caixa da estrutura do produto;
  2. caixa dedicada a este produto, pelo nome do projeto, da BOM ou da estrutura. Ex.: JV0151 → VC90035;
  3. a menor caixa genérica que serve;
  4. se nenhuma serve, ou se sobra espaço demais, caixa dedicada a comprar, com as medidas.
  - Caixa dedicada a outro produto só entra por último, com aviso.
  - Quando há caixa do estoque, o desenho para o fabricante mostra o aviso de que só é necessário para comprar uma dedicada.
- **Expedição do lote com as caixas do estoque:**
  - **Colmeia:** para cada caixa cadastrada calcula quantas placas cabem, com células, andares (a caixa não é deitada), peso máximo e caixa dedicada a outro produto fora.
  - **Master:** quantas caixas individuais cabem em cada caixa cadastrada.
  - **Estoque ou dedicada:** fica a caixa do estoque se ela não aumentar o número de caixas em mais de 25 % em relação à dedicada sob medida; senão fica a dedicada. A outra opção aparece como observação.
  - **Master pouco ocupada:** se a master do estoque fica com menos de 45 % do volume ocupado, aparece aviso.
  - **Produto com caixa individual própria** (da estrutura ou dedicada a ele): o modo automático sugere caixas individuais (+ master), mesmo acima do limite da colmeia.
  - **Lista de materiais:** diz o código de cada caixa do estoque ou "dedicada, comprar".

**v1.15.0 — Expedição do lote (aba 8): colmeia com andares e caixa master.**
- **Duas formas de embalar**, sempre com cada placa no seu saco bolha antiestático (`core/shipping.py`):
  - **Colmeia:** caixa com divisórias de papelão, com as placas em pé, uma por célula. Pode ter vários andares, separados por uma chapa de papelão, com chapa opcional também no fundo e no topo.
  - **Caixa individual + master:** cada placa na sua caixa, com a medida da regra de embalagem. A partir de uma quantidade de caixas, elas vão juntas numa caixa master, a caixa de entrega ao cliente.
- **Escolha automática:** colmeia a partir de 20 placas no lote; abaixo disso, caixa individual, com master a partir de 5 caixas. Os dois limites são editáveis, e o modo pode ser forçado.
- **Quantas placas por caixa:** a colmeia é dimensionada pela peça que limita primeiro: o peso máximo da caixa cheia (padrão 12 kg, para não danificar as placas de baixo), as medidas máximas (padrão 600 x 400 x 400 mm) e o número máximo de andares (padrão 3).
  - Testa a placa em pé sobre o lado maior e sobre o lado menor, ou só a escolhida.
  - O lote é dividido por igual entre as caixas (ex.: 200 placas em 2 caixas de 100, e não 135 + 65).
  - Na quantidade que cabe numa caixa só, escolhe a menor caixa que leva o lote, sem andar vazio e evitando caixa comprida e estreita.
- **Caixa master:** é montada da mesma forma: caixas individuais pelas medidas externas (parede do papelão), em camadas, com peso máximo de 15 kg e medidas máximas de 600 x 400 x 400 mm.
- **Peso:**
  - a placa é estimada pelo laminado FR-4 mais 0,05 g por SMD e 1,5 g por PTH, com +10 %. O valor aparece marcado "estimado"; pese uma placa e digite o real;
  - o saco bolha, a caixa (pela chapa FEFCO 0201 e a gramatura da onda), a colmeia e as chapas entram no peso.
- **Resultado:**
  - placas por caixa, número de caixas, peso por caixa e peso total do lote;
  - lista de materiais: sacos bolha, caixas, colmeias, chapas separadoras, caixas individuais e masters, com as medidas;
  - avisos, como células vazias a calçar e peso estimado.
- **Desenho:** vista superior da colmeia (ou da master) e corte com os andares (ou as camadas de caixas).
- **Onde aparece:**
  - aba 8 · Expedição;
  - linha no Resumo Comercial;
  - página "Expedição do Lote" no PDF técnico;
  - segunda página no PDF de embalagem para o fabricante.
- **Parâmetros:**
  - "Salvar como padrão" grava os limites em `~/.vri_gerberquote/expedicao.json`;
  - cada orçamento salvo no projeto guarda os parâmetros de expedição usados.

**v1.14.1 — contagem sem Pick & Place: passivos 0603 lado a lado, SOT-23-5, MSOP, conectores PTH e furação duplicada (035.01210 / O2 Cell).**
- **Furação copiada em duas pastas** (ex.: `Cel_O2.TXT` na raiz e em `FAB/NC Drill`): arquivo idêntico entra uma vez só, e furo repetido na mesma posição e com o mesmo Ø conta uma vez. Antes cada furo contava em dobro (P2 e P1 dobravam e o furo de fixação virava "componente").
- **Passivo de pad quase quadrado** (0603 com pad 1,0 x 0,9 mm): o par é procurado do lado da face longa do pad. Em fileiras de capacitores e resistores lado a lado (C19, C18, R7, C13, C15...), cada um passa a ser 1 componente, e não mais pares cruzados com o vizinho.
- **Passivos ponta a ponta:** numa fileira de 4, 6... pads iguais, com vãos alternados (par, componentes, par), os pares são feitos a partir da ponta. Exemplos: C31/C4 e os pares da linha de baixo do lado BOT.
- **Grade de passivos não é BGA:** só é BGA a matriz com o mesmo passo em x e y e pelo menos 75 % das posições ocupadas. Antes, 4 capacitores empilhados mais 1 vizinho viravam um "BGA" de 10 pads.
- **CI de passo fino (MSOP/TSSOP):** pinos de 0,45 mm, cada um no seu pad de cobre, não são mais unidos como "pad dividido". O U1 (AD8221 MSOP-8) passa a ter 8 terminais.
- **SOT-23-5/6 com serigrafia "[ ]":** fileira de 3 pinos mais 1 a 3 pinos em frente formam 1 componente, mesmo que os colchetes da serigrafia separem as colunas (REG1 LDK320).
- **PTH:**
  - o quadradinho do pino 1 dentro do contorno do conector pertence ao conector (P2 com 4 pinos);
  - o terminal de 1 pino com corpo retangular próprio na serigrafia (Faston 62395-1, P3) conta como componente;
  - o anel em volta de furo de fixação (Ø ≥ 2,5 mm) não conta;
  - um contorno aberto com janelinhas internas (barra lateral, marca do pino 1) agrupa os furos de dentro (P1).
- **BOM:**
  - pinos de choke de modo comum (4), de Molex KK 22-11/22-27 (vias pelo código) e de "SOT23" seguido de "200 mA" (antes virava 200 pinos);
  - tecnologia SMD pelo sufixo de encapsulamento do part number (TI DBV/DGK/PW..., ADI ARMZ, Maxim ESA).

**v1.14.0 — barra de menus padrão Windows e uma tela só ao abrir.**
- **Sem tela de entrada:** o programa abre direto na janela principal, maximizado. Clientes e projetos ficam em Arquivo › Abrir projeto salvo e são pedidos ao salvar o orçamento.
- **Arquivo:**
  - Novo orçamento (Ctrl+N): pergunta se salva o atual e abre uma janela limpa, já na importação;
  - Abrir projeto salvo (Ctrl+O) e Projetos recentes (os 8 últimos);
  - Importar arquivos (Ctrl+I);
  - Salvar orçamento (Ctrl+S) e Salvar orçamento como, para outro projeto ou cliente (Ctrl+Shift+S);
  - Fechar projeto (Ctrl+W);
  - exportar PDF técnico (Ctrl+E), desenho de embalagem e planilha do orçamento (Ctrl+Shift+E);
  - Sair.
- **Editar:** carregar, revisar e remover a BOM (Ctrl+B, Ctrl+R) e Parâmetros de tempo (Ctrl+T).
- **Exibir:** as 7 abas (Ctrl+1 a Ctrl+7), mostrar/ocultar o painel de resumo e tela cheia (F11).
- **Ferramentas:** aba de preços e pasta de dados e configurações. A administração de usuários aparece aqui quando o login for religado.
- **Ajuda:** registro de erros (erros.log) e Sobre o VRI360 (F1).
- **Barra de ferramentas:** Novo, Abrir, Salvar, Importar e Exportar PDF técnico.
- **Ao fechar:** se houver alterações não salvas, pergunta se salva (Salvar / Não salvar / Cancelar).

**v1.13.1 — reconhecimento de LEDs de vários terminais, conectores SMD de fileira única e fiduciais (sem Pick & Place).**
- **LED RGB / array de 2 colunas:** pads empilhados com fresta de até 0,5 mm entre as fileiras e as mesmas fileiras nas duas colunas formam UM componente (ex.: SMLVN6 de 6 pads em 2x3). Antes, cada fileira virava um "passivo".
  - Ficam separados os passivos empilhados em que cada fileira tem o seu desenho de corpo na serigrafia.
  - Ficam separados os 0402/0603 lado a lado, porque as colunas ficam perto demais em relação ao passo.
- **Conector SMD de fileira única** (Micro-Lock, Pico-Lock, JST SH/GH): 4 ou mais terminais iguais e alongados, em passo constante de até 2,6 mm, viram 1 componente, junto com as abas de fixação.
- **Fiducial na camada de pasta:** pad redondo isolado, de 0,5 a 2 mm, com abertura de máscara concêntrica pelo menos 1,6 vez maior, não conta como componente. O programa avisa quantos foram ignorados.
- **BOM:**
  - colunas "Vendor" e "Vendor PN" são lidas como fabricante e part number;
  - a linha de total no rodapé da lista não vira mais 15 itens "sem designador";
  - item que a BOM só supôs PTH (ex.: "HEADER") passa a SMD quando o Drill não tem nenhum furo metalizado de componente, com aviso.

**v1.13.0 — o programa passa a se chamar VRI360; login desligado por enquanto.**
- **Novo nome em todo o programa:**
  - telas, títulos e PDF técnico;
  - planilha e e-mails;
  - executável `VRI360.exe`, instalador `VRI360_Setup_<versão>_Windows_x64.exe` e pasta `C:\Program Files\VRI\VRI360`;
  - app do macOS "VRI360.app".
- **Instalador:** o instalador mantém o mesmo identificador (AppId) e atualiza a instalação antiga.
- **Configurações:** logins dos distribuidores, parâmetros, cadastro Protheus e dados continuam em `~/.vri_gerberquote` e não se perdem.
- **Login (usuário/senha com código por e-mail) desligado:** o programa abre direto na tela de clientes e projetos. O código do login, do cadastro e da administração de usuários continua pronto (`core/users.py`, `ui/login_dialog.py`, `ui/admin_dialog.py`) para ser ligado depois.
- **Quem salvou:** o orçamento grava o usuário do Windows.

**v1.12.0 — acesso por usuário e senha, e clientes/projetos/orçamentos salvos.**
- **Login antes de abrir o programa** (`core/users.py`, `ui/login_dialog.py`):
  - **Cadastro:** nome, e-mail, usuário e senha (mínimo 8 caracteres, com letras e números). Um código de 6 dígitos vai para o e-mail do cadastro e vale 15 minutos (até 5 tentativas; "Reenviar código").
  - **Liberação:** depois de confirmar o código, o cadastro fica "aguardando liberação" até o TI liberar e definir o perfil: Comprador, Orçamentos, Vendas, Engenharia ou TI.
  - **Primeiro acesso:** o primeiro usuário cadastrado vira o **TI** (acesso total) e já entra liberado depois de confirmar o e-mail.
  - **Senha esquecida:** "Esqueci a senha" manda um código para o e-mail do cadastro.
  - **Senha errada:** 5 senhas erradas seguidas travam o login por 5 minutos.
  - **Armazenamento:** senhas e códigos são guardados só como hash PBKDF2-SHA256.
- **E-mail de envio dos códigos** (`core/mailer.py`):
  - SMTP configurado pelo TI: servidor, porta, STARTTLS/SSL, usuário, senha e remetente, com botão de e-mail de teste.
  - Fica em `~/.vri_gerberquote/email.json`, com permissão 600.
  - Microsoft 365: smtp.office365.com:587. Gmail: smtp.gmail.com:587, com senha de app.
- **Menu Usuários (só TI)** (`ui/admin_dialog.py`):
  - liberar cadastros e definir ou trocar o perfil;
  - bloquear e desbloquear;
  - apagar cadastro não liberado;
  - configurar o e-mail de envio;
  - escolher a pasta de dados, que pode ser uma pasta da rede para vários computadores; os dados atuais são copiados para lá.
  - As permissões de cada perfil ainda não restringem telas (próxima etapa).
- **Tela inicial de orçamentos** (`ui/start_dialog.py`, `core/projects.py`):
  - Abre depois do login.
  - **Novo orçamento:** empresa, contato, nome do projeto e quantidade do lote → "Adicionar e salvar".
  - **Lista:** clientes, com busca, e os projetos de cada um, com o último orçamento (data, preço do lote, quem fez).
  - **Botões:** "Abrir projeto", "Abrir planilha do último orçamento" e "Continuar sem projeto".
  - Um cliente pode ter vários projetos.
- **Salvar orçamento no projeto (Ctrl+S, menu Orçamentos):**
  - copia o Gerber/Drill, a BOM e o centroide para a pasta do projeto;
  - grava os parâmetros da aba 7, os preços manuais, o resumo e a planilha do orçamento;
  - cada salvamento é uma versão nova em `dados/projetos/<id>/orcamentos/<data-hora>/`.
- **Abrir projeto:** carrega os arquivos guardados, o lote, os parâmetros e os preços manuais do último orçamento.
- **Dados:** banco SQLite em `~/.vri_gerberquote/dados/vri.db`.

**v1.11.3 — mensagem clara para chave da Mouser recusada.**
- **"Invalid unique identifier":** quando a Mouser recusa a chave com essa mensagem, o "Testar" agora explica que é preciso usar a chave da **Search API**. A Mouser dá chaves separadas para Search, Cart e Order. A mensagem também lembra de conferir se a chave foi copiada inteira.
- **Limpeza da chave:** espaços, aspas e caracteres invisíveis que vêm junto ao copiar do e-mail ou do site são retirados antes do envio.
- **`erros.log`:** recusas dos distribuidores e fabricantes (chave inválida, limite de consultas) não são mais gravadas lá. O arquivo fica só para erros do programa.

**v1.11.2 — o programa não fecha mais ao testar um login.**
- **Causa:** na aba 7, as tarefas em segundo plano (botão "Testar" dos logins, "Buscar preços", "Cotar PCB") não ficavam referenciadas. Durante a consulta na internet, o Python podia apagar o objeto que recebe a resposta. No Windows, a resposta ia para um objeto destruído e o programa fechava sem mensagem. As tarefas agora ficam vivas até a resposta chegar na tela, como já era feito nas tarefas da janela principal.
- **Registro de erros** (`core/crashlog.py`): erros inesperados e falhas graves do Python/Qt são gravados em `~/.vri_gerberquote/erros.log` (Windows: `C:\Users\<usuário>\.vri_gerberquote\erros.log`). Na tela aparece um aviso e o programa continua aberto. O log não grava chaves de API: elas aparecem como `***`.

**v1.11.1 — ciclo de vida de cada item no fabricante.**
- **De onde vem:** o status informado pelos distribuidores na busca de preços (`core/lifecycle.py`):
  - Mouser: `LifecycleStatus`;
  - DigiKey: `ProductStatus`;
  - Octopart/Nexar: especificação `lifecyclestatus`.
- **Categorias:** Ativo, Ativo (lançamento), Não recomendado p/ novos projetos (NRND), Fim de vida / última compra (EOL/LTB), Obsoleto e Descontinuado no distribuidor.
- **Pior caso:** vale o pior status informado para o part number cotado, porque um distribuidor pode atualizar antes do outro. "Descontinuado no distribuidor" (ex.: "Discontinued at Digi-Key") só aparece se nenhum distribuidor informar o status do fabricante.
- **Onde aparece:**
  - nova coluna "Ciclo de vida" na tabela da aba 7, colorida, com o que cada distribuidor disse na dica;
  - coluna "Ciclo de vida (fabricante)" nas abas Materiais (coluna Y, com comentário por distribuidor) e Compra EUA/China/Europa;
  - contagem de obsoletos / fim de vida / NRND no Resumo;
  - aviso para avaliar substituto antes de fechar o pedido.
- **Planilha:** a coluna "Rota" da aba Materiais passou para AA, e as fórmulas foram ajustadas.

**v1.11.0 — PCB cotada direto nos fabricantes (JLCPCB e PCBWay), custo posto da PCB e NCM do produto.**
- **Cotação da PCB por API** (`core/pcb_quote.py`): botão "Cotar PCB nos fabricantes" na aba 7.
  - Usa X × Y e layers do Gerber, o lote da seção 6 e, da tela, acabamento, cor da máscara e espessura.
  - Cota em todos os fabricantes com chave cadastrada e escolhe o menor preço + frete.
  - Preenche sozinho: PCB em US$, frete, fornecedor e rota "remessa própria".
  - **PCBWay:** `POST https://api-partner.pcbway.com/api/Pcb/PcbQuotation`, cabeçalho `api-key`. A quantidade sobe para a próxima da tabela da PCBWay (ex.: lote de 180 → 200 placas), e o preço do lote é o dessa quantidade.
  - **JLCPCB:** Pricing API `POST /pcb/calculate`, assinatura `JOP-HMAC-SHA256`. O formato da resposta não é público; conferir com a documentação do portal quando a chave for liberada.
  - As duas APIs exigem aprovação do fabricante. As chaves ficam em Logins, só no computador, com botão "Testar".
- **PCB importada com custo posto completo** (rota "remessa própria do fabricante", padrão):
  - CIF = (PCB + frete + seguro) × câmbio;
  - II 9,6 % e IPI 6,5 % pela NCM da PCB: 8534.00.13 (1 layer), 8534.00.33 (2 layers) ou 8534.00.51 (multicamadas);
  - PIS/COFINS-Importação e ICMS-PR por dentro, com os mesmos créditos dos componentes;
  - mais as despesas da remessa (courier, desembaraço).
  - O valor posto é repassado sem MCL, mas paga os tributos da venda no preço. A opção "segue no kit dos EUA" continua disponível.
- **Planilha:** a aba "Importação" ganhou a linha "PCB nua (remessa do fabricante)" (linha 23), com II e IPI próprios (H10/H11), toda em fórmulas. O total passou para P25 e a parte da PCB para P26.
- **NCM do produto** (placa montada) na formação de preço:
  - Ao digitar o NCM, o IPI da nota vem da tabela de referência (`core/ncm.py`, TIPI 2022 + ADE RFB 1/2026), e o campo continua editável.
  - Exemplos da tabela: 8538.90.90 = 9,75 %, 8473.30.49 = 15 %, 8537.10.90 = 9,75 %, 8504.40.90 = 9,75 %.
  - NCMs próprios entram em `~/.vri_gerberquote/ncm.json`.
  - O NCM aparece na "Formação de preço" (linha do IPI) e no "Resumo".

**v1.10.4 — estrutura do Protheus sem os códigos VRI.**
- **Linha sem "Filho" entra na lista:** quando a coluna Filho está vazia, a linha continua valendo se tiver descrição, texto de engenharia ou designadores. Antes ela era descartada e o orçamento saía só com as linhas que tinham código.
- **Código VRI buscado no cadastro do Protheus** (planilha carregada na aba 7):
  - primeiro pelo part number do Texto Engenharia (mesmo PN e outra embalagem);
  - entre vários cadastros do mesmo PN, vence o de descrição e texto de engenharia mais parecidos com os da estrutura;
  - cadastro de outra tecnologia vai para o fim (ex.: "C.I. PTH ULN2803A" para o ULN2803 SMD);
  - itens sem part number (embalagem, selo) são achados pela descrição igual.
- **Na tabela e no Excel:** o código sugerido entra em "Código VRI (mesmo PN)" com a marcação "código sugerido do cadastro", e os demais cadastros do mesmo PN ficam na observação.
- **Conferência na V29-151R02:** com a estrutura sem códigos, o programa recuperou o código original em todas as 116 linhas que têm código (a PCI fica fora do orçamento). A contagem ficou igual à da estrutura completa: 884 SMD e 68 PTH.

**v1.10.3 — footprint duplo SMD/PTH e alternativos no mesmo lugar (V29-151R02).**
- **A pasta de solda manda:** quando a camada Paste tem os pads do footprint (um par simétrico de pads iguais em volta do centro do centroide), o componente é SMD. Isso vale mesmo que o nome do footprint diga PTH ou que existam furos da versão PTH entre os pads. Exemplos: capacitores "CAPACITOR_CASE_F_E_PTH" (C33, C58, C65, C71), resistores 2512 "resistorjv151_sw2" (R22, R25, R31, R54, R268), "CAPACITOR_4030" (R121, R256–R263) e o indutor L4.
- **D2PACK** (grafia do Altium com "CK") é reconhecido como SMD (Q1, Q2).
- **Footprints alternativos no mesmo lugar** (até 1 mm, mesmo lado) contam uma vez só, também sem BOM ou quando a BOM não cobre o centroide. Exemplos: D124 duas vezes no centroide, D130 sob o D14.
- Na V29-151R02, com a estrutura que não casa com o centroide (JV0151G160), a contagem passou de 881 SMD / 75 PTH para 895 / 57. Com a estrutura correta continua 884 / 68, pois ali vale a tecnologia da BOM.

**v1.10.2 — Planilha do orçamento 100 % em fórmulas.**
- **Materiais:** "Qtd cotada" e "Preço unit. US$" são células amarelas (editáveis). "Total US$" = Qtd × Preço, "Comprar" = Necessário − Usar do estoque, e "Custo posto R$" = Total × fator R$/US$ da rota. A nova coluna "Rota" (EUA/China) diz em qual remessa o item entra. Uma linha TOTAL soma as colunas.
- **Compra EUA/China/Europa:** Total = Qtd × Preço, com TOTAL em SUM.
- **Importação:** a mercadoria de cada rota é um SUMIF da aba Materiais (+ PCB importada e frete da China quando vão no kit). Daí saem, em cadeia, seguro, CIF, II, IPI, PIS, COFINS, ICMS por dentro, créditos (1/0), despesas e custo posto. Câmbio, alíquotas e fretes são editáveis.
- **Formação de preço:** componentes = custo posto da aba Importação. Montagem = (s/placa × lote ÷ 3600 + setup ÷ 60) × R$/h. Processos = horas × R$/h. Verniz = aba Conformal coating × lote × câmbio. PCB, stencil (qtd × preço × cobrar 1/0) e frete (× CIF 1/0) também são fórmulas. Os tributos da venda, a MCL, o preço, o total da nota e a conferência seguem a mesma cadeia.
- **Resumo:** referencia as outras abas.
- Basta trocar um preço manual na aba Materiais para preço de venda e nota recalcularem sozinhos. A conferência com o LibreOffice bate com o app (teste automático).

**v1.10.1 — SMD sem BOM nem centroide: DPAK lado a lado, conector FFC e pares de passivos (PCB0032).**
- **DPAK, D2PAK e SOT-223:** são resolvidos antes de tudo. A aba grande (≥ 12 mm²) pega os terminais de mesmo tamanho, centrados no eixo dela, a até 5 mm da borda. Assim os pinos de dois DPAK lado a lado (Q5/Q6) não são mais pareados entre si, e um capacitor vizinho na faixa do VR3 (C18) fica de fora.
- **Conector SMD (FFC/FPC):** uma fileira de 4 ou mais terminais com 2 pads de fixação iguais, simétricos e além das pontas, conta como 1 componente (P3, 8 + 2 pads).
- **Pad de outro tamanho perto de um desenho:** se o pad só encosta de longe (mais de 0,3 mm) no desenho de serigrafia de outro componente, cujos pads estão colados nele, ele não entra no grupo. Exemplo: o pad de baixo do capacitor C41–C45 junto ao colchete do diodo SOT D7–D11.
- **Par "cruzado":** dois pads iguais unidos de longe, quando cada um tem um pad igual sozinho mais perto, com o mesmo deslocamento, viram dois pares (C25/C26).

### Decisões de projeto (ajustáveis)

- **Vias × PTH de componente**: furos metalizados com Ø ≤ 0,50 mm são tratados como vias e não
  caracterizam montagem PTH (senão toda placa SMD com vias seria "PTH"). O limiar é editável na
  tela (`Ø máx. de via`). Independentemente dele, furo sem abertura na máscara de solda é via
  coberta, furo sem corpo na serigrafia não é componente e furo de 0,70 mm ou mais **com** abertura
  na máscara é terminal de componente (um limite alto, como 0,95 mm, não apaga DIPs e radiais).
- **Paste ausente**: seguindo a regra, sem Paste o SMD do lado não é contabilizado; o sistema
  avisa quando a máscara de solda indica aberturas fora de furos e o orçamentista pode
  reclassificar a máscara como Paste no dropdown.
- **Borda da placa em qualquer layer**: todos os candidatos (GKO, GML, GM, GM1…GM32, Edge Cuts,
  Outline, Profile) são analisados; cada contorno fechado é testado contra os pads e furos e vence o
  **menor que contém todos** (um keep-out recuado que deixa componentes de fora é descartado; uma
  moldura/carimbo num layer mecânico é maior e perde). Em empate, GKO/Edge Cuts têm prioridade.
  O arquivo escolhido aparece com 📐 na lista e no PDF; marcar um layer manualmente como Outline
  força a escolha.
- **Sem contorno**: dimensões pelo envelope do cobre/furação, com alerta.
- **Drill Altium combinado** (`;TYPE=PLATED` e `;TYPE=NON_PLATED` no mesmo arquivo): plating por
  ferramenta.

## Testes

```bash
pytest -v
```

Cobre os 3 cenários obrigatórios (4L com `/Gerber` e `/Drill` + Bot vazio; 2L só SMD com NPTH;
1L só PTH), as regras de altura/embalagem, classificação de KiCad/X2/Eagle, parsers, PDF, BOM
(Altium xlsx, KiCad csv, planilha brasileira), vias cobertas/sem serigrafia e um teste de fumaça da
interface (offscreen), e o orçamento de materiais com respostas simuladas das
APIs. 260 testes (v1.17.0: + máquinas da IPC-1720A e solda PTH; v1.16.0: + cadastro de caixas e aba Embalagem única; v1.15.0: + expedição; v1.14.1: + placa O2 Cell; v1.14.0: + menus e Novo orçamento; v1.13.1: + LED 2x3, conector de fileira única, fiducial e BOM com Vendor PN; v1.13.0: nome VRI360, login desligado; v1.12.0: + usuários, código por e-mail, liberação pelo TI, clientes/projetos/orçamentos salvos e telas; v1.11.3: + chave Mouser recusada; v1.11.2: + registro de erros e tarefas da aba 7; v1.11.1: + ciclo de vida; v1.11.0: + cotação de PCB por API, PCB em remessa própria, NCM; v1.10.4: + estrutura sem código VRI; v1.10.3: + footprint duplo SMD/PTH; v1.10.2: + planilha do orçamento com fórmulas, recalculada no LibreOffice; v1.8/1.9: + LCSC, origem EUA/China, estoque e cadastro Protheus, embalagem do cadastro, estrutura do Protheus, contagem BOM + centroide e alturas por part number).
