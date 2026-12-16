from decimal import Decimal

from services.ingestion.line_items import normalize_line, explicit_lots
from services.ingestion.connectors.ted.normalize import parse_bulk_xml_package, normalize_ted_notice


def test_normalized_quantity_price_and_tax_basis():
    line = normalize_line({'short_description': 'Sugar', 'quantity': '5000', 'unit': 'g',
                           'cost_without_vat': '10,50', 'cpv_codes': ['15830000-5']},
                          source_line_id='line1', currency='EUR')
    assert line['quantity'] == 5
    assert line['unit'] == 'KG'
    assert line['unit_price'] == Decimal('2.10')
    assert line['tax_basis'] == 'NET'


def test_unknown_pack_size_and_missing_quantity_do_not_create_comparison():
    for quantity, unit in [(None, 'EA'), (0, 'EA'), (10, 'box of 12'), ('NaN', 'EA')]:
        line = normalize_line({'description': 'Pens', 'quantity': quantity, 'unit': unit,
                               'cost_without_vat': 100}, source_line_id='line1', currency='EUR')
        assert line['unit_price'] is None


def test_flattened_ted_arrays_cannot_imply_lot_supplier_associations():
    assert explicit_lots({'lot-identifier': ['LOT-1', 'LOT-2'], 'winner-name': ['A', 'B']}) == []


def test_xml_lots_keep_distinct_classification_currency_and_suppliers():
    raw = parse_bulk_xml_package(b'''<Notice><NoticeId>test</NoticeId>
        <Lot><ID>LOT-1</ID><Title>Machines</Title><CpvCode>30100000</CpvCode>
        <EstimatedValue currencyID="USD">500</EstimatedValue><Supplier><Name>A</Name></Supplier></Lot>
        <Lot><ID>LOT-2</ID><Title>Furniture</Title><CpvCode>39100000</CpvCode>
        <EstimatedValue currencyID="EUR">200</EstimatedValue><Supplier><Name>B</Name></Supplier></Lot>
        </Notice>''')[0]
    lots = normalize_ted_notice(raw, ted_notice_id='test').lots
    assert lots[0]['currency'] == 'USD'
    assert lots[1]['cpv_codes'] == ['39100000']
    assert lots[1]['suppliers'][0]['name'] == 'B'


def test_eforms_resolves_signed_tender_party_and_company_references():
    raw = parse_bulk_xml_package(b'''<ContractAwardNotice><ID>notice</ID>
      <Organizations><Organization><Company><ID>ORG-1</ID><PartyName><Name>Winner</Name></PartyName>
      <PartyLegalEntity><CompanyID>VAT1</CompanyID></PartyLegalEntity></Company></Organization></Organizations>
      <NoticeResult><TenderingParty><ID>TPA-1</ID><Tenderer><ID>ORG-1</ID></Tenderer></TenderingParty>
      <LotTender><ID>TEN-1</ID><TenderLot><ID>LOT-1</ID></TenderLot><TenderingParty><ID>TPA-1</ID></TenderingParty>
        <LegalMonetaryTotal><PayableAmount currencyID="EUR">120</PayableAmount></LegalMonetaryTotal></LotTender>
      <LotTender><ID>TEN-2</ID><TenderLot><ID>LOT-2</ID></TenderLot><TenderingParty><ID>TPA-1</ID></TenderingParty>
        <LegalMonetaryTotal><PayableAmount currencyID="EUR">999</PayableAmount></LegalMonetaryTotal></LotTender>
      <SettledContract><ID>CON-1</ID><LotTender><ID>TEN-1</ID></LotTender></SettledContract></NoticeResult>
      <ProcurementProjectLot><ID>LOT-1</ID><ProcurementProject><Name>First lot</Name></ProcurementProject></ProcurementProjectLot>
      <ProcurementProjectLot><ID>LOT-2</ID><ProcurementProject><Name>Second lot</Name></ProcurementProject></ProcurementProjectLot>
    </ContractAwardNotice>''')[0]
    lots = normalize_ted_notice(raw, ted_notice_id='notice').lots
    assert lots[0]['awarded_value'] == '120'
    assert lots[0]['suppliers'][0]['name'] == 'Winner'
    assert lots[1]['awarded_value'] is None and lots[1]['suppliers'] == []


def test_eforms_namespaced_company_ids_resolve_lot_winners():
    # Real eForms nests organisation IDs in cac:PartyIdentification/cbc:ID.
    raw = parse_bulk_xml_package(b'''<ContractAwardNotice
      xmlns="urn:oasis:names:specification:ubl:schema:xsd:ContractAwardNotice-2"
      xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
      xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
      xmlns:ext="urn:oasis:names:specification:ubl:schema:xsd:CommonExtensionComponents-2"
      xmlns:efac="http://data.europa.eu/p27/eforms-ubl-extension-aggregate-components/1"
      xmlns:efext="http://data.europa.eu/p27/eforms-ubl-extensions/1">
      <ext:UBLExtensions><ext:UBLExtension><ext:ExtensionContent><efext:EformsExtension>
        <efac:NoticeResult>
          <efac:LotTender><cbc:ID schemeName="tender">TEN-0001</cbc:ID>
            <cac:LegalMonetaryTotal><cbc:PayableAmount currencyID="EUR">120</cbc:PayableAmount></cac:LegalMonetaryTotal>
            <efac:TenderingParty><cbc:ID schemeName="tendering-party">TPA-0001</cbc:ID></efac:TenderingParty>
            <efac:TenderLot><cbc:ID schemeName="Lot">LOT-0001</cbc:ID></efac:TenderLot>
          </efac:LotTender>
          <efac:SettledContract><cbc:ID schemeName="contract">CON-0001</cbc:ID>
            <efac:LotTender><cbc:ID schemeName="tender">TEN-0001</cbc:ID></efac:LotTender></efac:SettledContract>
          <efac:TenderingParty><cbc:ID schemeName="tendering-party">TPA-0001</cbc:ID>
            <efac:Tenderer><cbc:ID schemeName="organization">ORG-0003</cbc:ID></efac:Tenderer></efac:TenderingParty>
        </efac:NoticeResult>
        <efac:Organizations><efac:Organization><efac:Company>
          <cac:PartyIdentification><cbc:ID schemeName="organization">ORG-0003</cbc:ID></cac:PartyIdentification>
          <cac:PartyName><cbc:Name>Winner SA</cbc:Name></cac:PartyName>
          <cac:PartyLegalEntity><cbc:CompanyID>EL123456789</cbc:CompanyID></cac:PartyLegalEntity>
        </efac:Company></efac:Organization></efac:Organizations>
      </efext:EformsExtension></ext:ExtensionContent></ext:UBLExtension></ext:UBLExtensions>
      <cbc:ID schemeName="notice-id">6d1d2c7e-0000-4000-8000-000000000001</cbc:ID>
      <cac:ProcurementProjectLot><cbc:ID schemeName="Lot">LOT-0001</cbc:ID>
        <cac:ProcurementProject><cbc:Name>Lot one</cbc:Name></cac:ProcurementProject></cac:ProcurementProjectLot>
    </ContractAwardNotice>''')[0]
    lot = normalize_ted_notice(raw, ted_notice_id='notice').lots[0]
    assert lot['awarded_value'] == '120'
    assert [supplier['name'] for supplier in lot['suppliers']] == ['Winner SA']
    assert lot['suppliers'][0]['vatNumber'] == 'EL123456789'
    assert lot['suppliers'][0]['organizationId'] == 'ORG-0003'
