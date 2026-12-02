"""Estrutura do Protheus sem os códigos VRI (coluna Filho vazia): todas as linhas entram no orçamento e
o código VRI é buscado no cadastro, o mais parecido com o texto da estrutura."""
from core.bom import TECH_SMD
from core.bom_protheus import parse_structure_rows
from core.erp import StockIndex, StockItem, allocate_stock
from core.pricing import QuoteParams, build_quote

HDR = ["Pai", "Alt.", "Sequência", "Filho", "Tipo", "Qtde Ligação", "Posição Desenho", "Comentário",
       "Descrição Filho", "Texto Engenharia Filho", "Ativo Inativo Filho"]


def _rows():
    return [HDR,
            ["P1", "1", "10", "13473BA386", "Comprado", "1", "SMD", "CI1", "CIRCUITO INTEGRADO SMD BUFFER",
             "CI SMD Octal Buffers\nSN74HC244DW TI", "Ativo"],
            ["P1", "1", "20", "", "Comprado", "2", "SMD", "R1, R2", "RESISTOR SMD 0805 100K 1%",
             "Resistor smd 0805 100k 1%\nRc0805FR-07100KL Yageo", "Ativo"],
            ["P1", "1", "30", "", "Comprado", "1", "SMD", "U5", "TRANSISTOR SMD DARLINGTON",
             "TRANSISTOR SMD DARLINGTON ARRAYS SOIC18 WIDE\nULN2803LW ALL", "Ativo"],
            ["P1", "1", "40", "", "Comprado", "1", "", "", "SELO PRODUTOS EASSA", "SELO PRODUTOS EASSA 9M", "Ativo"]]


def _item(code, desc, eng, pn):
    return StockItem(code=code, desc=desc, pn=pn, eng_text=eng, has_qty=False)


def test_linhas_sem_codigo_entram_e_o_codigo_vem_do_cadastro():
    bom = parse_structure_rows(_rows(), "estrutura.xls")
    assert len(bom.lines) == 4 and bom.lines[1].tech == TECH_SMD and bom.lines[1].designators == ["R1", "R2"]
    items = [_item("13432BB659", "RESISTOR SMD 0805 100K 1/8W 1%", "RESISTOR SMD 0805 100K 1/8W 1%\nRC0805FR-07100KL YAGEO", "RC0805FR-07100KL"),
             _item("51901493", "RESISTOR SMD 0805 100K 1%", "Resistor smd 0805 100k 1%\nRc0805FR-07100KL Yageo", "RC0805FR-07100KL"),
             _item("015.630.2803-6", "C.I. PTH ULN2803A", "C.I. DRIVER\nULN2803A ST", "ULN2803A"),
             _item("13473BA337", "TRANSISTOR SMD DARLINGTON", "TRANSISTOR SMD DARLINGTON ARRAYS SOIC18 WIDE\nULN2803LW ALL", "ULN2803LW"),
             _item("51921994", "SELO PRODUTOS EASSA", "SELO PRODUTOS EASSA 9M", "")]
    st = allocate_stock(bom, StockIndex(items), {i: 1 for i in range(4)})
    q = build_quote(bom, 10, QuoteParams(), stock=st)
    codes = {l.bom_line.description: l.erp_codes_pn for l in q.lines}
    assert len(q.lines) == 4
    assert codes["RESISTOR SMD 0805 100K 1%"] == "51901493"           # texto igual ao da estrutura
    assert codes["TRANSISTOR SMD DARLINGTON"] == "13473BA337"         # o PTH ULN2803A fica de fora
    assert codes["SELO PRODUTOS EASSA"] == "51921994"                 # sem PN: pela descrição
    assert codes["CIRCUITO INTEGRADO SMD BUFFER"] == "13473BA386"     # código que veio na estrutura
