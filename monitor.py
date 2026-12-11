from datetime import datetime
import json
import os
from pathlib import Path
import time
from urllib.parse import quote
import requests

# --- CONFIGURAÇÕES OTIMIZADAS PARA PLANO GRATUITO (250 buscas/mês) ---
ORIGENS_BUSCA = "GRU,CGH"
DESTINO = "SCL"

# 3 idas x 2 voltas = 6 buscas/dia + 1 consulta de agências = 7 créditos/dia (~210/mês)
DATAS_IDA = ["2027-08-11", "2027-08-12", "2027-08-13"]
DATAS_VOLTA = ["2027-08-16", "2027-08-17"]

ADULTOS = 2
CRIANCAS = 1
IDADE_CRIANCAS = "8"
BAGAGEM_MAO = 1
PRECO_ALVO = 5400.0

TELEGRAM_CHAT_ID_PADRAO = "9111219410"
ARQUIVO_HISTORICO = Path("historico_precos.json")


def enviar_telegram(mensagem: str) -> None:
  token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
  chat_id = os.environ.get("TELEGRAM_CHAT_ID", TELEGRAM_CHAT_ID_PADRAO).strip()
  url = f"https://api.telegram.org/bot{token}/sendMessage"
  resp = requests.post(
      url,
      json={
          "chat_id": chat_id,
          "text": mensagem,
          "parse_mode": "HTML",
          "disable_web_page_preview": True,
      },
      timeout=20,
  )
  resp.raise_for_status()


def consultar_serpapi(params: dict, tentativas: int = 3) -> dict:
  """Faz a requisição na SerpApi com timeout maior e tentativas automáticas."""
  ultimo_erro = None
  for tentativa in range(1, tentativas + 1):
    try:
      resp = requests.get(
          "https://serpapi.com/search.json", params=params, timeout=60
      )
      resp.raise_for_status()
      return resp.json()
    except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
      ultimo_erro = e
      if tentativa < tentativas:
        time.sleep(5)
  raise ultimo_erro


def buscar_agencias_seguras(
    api_key: str,
    origem: str,
    destino: str,
    ida: str,
    volta: str,
    booking_token: str,
) -> list[dict]:
  """Consulta as opções reais de emissão (Cia Aérea, Decolar, Expedia, Booking, etc.) para o voo campeão."""
  if not booking_token:
    return []

  params = {
      "engine": "google_flights",
      "departure_id": origem,
      "arrival_id": destino,
      "outbound_date": ida,
      "return_date": volta,
      "type": "1",
      "currency": "BRL",
      "hl": "pt",
      "gl": "br",
      "adults": ADULTOS,
      "children": CRIANCAS,
      "children_ages": IDADE_CRIANCAS,
      "bags": BAGAGEM_MAO,
      "booking_token": booking_token,
      "api_key": api_key,
  }

  try:
    dados = consultar_serpapi(params, tentativas=2)
    opcoes = dados.get("booking_options", [])
    resultados = []
    for item in opcoes:
      together = item.get("together", {})
      nome = together.get("book_with")
      preco = together.get("price")
      if nome and preco:
        resultados.append({
            "vendedor": nome,
            "preco": float(preco),
            "oficial": bool(together.get("airline", False)),
        })
    # Ordena do mais barato para o mais caro e remove duplicados
    resultados.sort(key=lambda x: x["preco"])
    unicos = []
    vistos = set()
    for r in resultados:
      if r["vendedor"] not in vistos:
        vistos.add(r["vendedor"])
        unicos.append(r)
    return unicos[:5]
  except Exception as e:
    print(f"Aviso ao consultar agências parceiras: {e}")
    return []


def consultar_amadeus(
    origem: str, destino: str, ida: str, volta: str
) -> dict | None:
  """Consulta opcional no GDS Amadeus (mesma base global de grandes agências) se as chaves estiverem nos Secrets."""
  client_id = os.environ.get("AMADEUS_CLIENT_ID", "").strip()
  client_secret = os.environ.get("AMADEUS_CLIENT_SECRET", "").strip()
  if not client_id or not client_secret:
    return None

  try:
    # 1. Autenticação OAuth2
    auth_resp = requests.post(
        "https://test.api.amadeus.com/v1/security/oauth2/token",
        data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        },
        timeout=20,
    )
    auth_resp.raise_for_status()
    token = auth_resp.json()["access_token"]

    # 2. Busca de ofertas reais para 2 adultos + 1 criança
    search_resp = requests.get(
        "https://test.api.amadeus.com/v2/shopping/flight-offers",
        headers={"Authorization": f"Bearer {token}"},
        params={
            "originLocationCode": origem,
            "destinationLocationCode": destino,
            "departureDate": ida,
            "returnDate": volta,
            "adults": ADULTOS,
            "children": CRIANCAS,
            "currencyCode": "BRL",
            "max": 5,
        },
        timeout=30,
    )
    search_resp.raise_for_status()
    ofertas = search_resp.json().get("data", [])
    if not ofertas:
      return None

    menor_oferta = min(ofertas, key=lambda o: float(o["price"]["total"]))
    preco_total = float(menor_oferta["price"]["total"])
    cias = menor_oferta.get("validatingAirlineCodes", [])
    cia_str = "/".join(cias) if cias else "GDS"
    return {"preco": preco_total, "cia": cia_str}
  except Exception as e:
    print(f"Aviso Amadeus: {e}")
    return None


def extrair_detalhes_voo(voo: dict) -> dict:
  """Extrai horários, números de voo e conexões do objeto retornado pela SerpApi."""
  trechos = voo.get("flights", [])
  if not trechos:
    return {
        "origem": "GRU/CGH",
        "cia": "Não informada",
        "escalas": 0,
        "hora_saida": "N/D",
        "hora_chegada": "N/D",
        "voos_codigos": "",
        "resumo_trechos": "Horários não informados",
    }

  primeiro = trechos[0]
  ultimo = trechos[-1]

  origem = primeiro.get("departure_airport", {}).get("id", "GRU/CGH")
  cia = primeiro.get("airline", "N/A")
  escalas = max(0, len(trechos) - 1)

  saida_raw = primeiro.get("departure_airport", {}).get("time", "")
  chegada_raw = ultimo.get("arrival_airport", {}).get("time", "")

  hora_saida = saida_raw.split(" ")[-1] if " " in saida_raw else saida_raw
  hora_chegada = (
      chegada_raw.split(" ")[-1] if " " in chegada_raw else chegada_raw
  )

  codigos = [
      t.get("flight_number", "") for t in trechos if t.get("flight_number")
  ]
  voos_str = " / ".join(codigos) if codigos else "N/D"

  detalhes_lista = []
  for t in trechos:
    dep_id = t.get("departure_airport", {}).get("id", "")
    dep_t = t.get("departure_airport", {}).get("time", "").split(" ")[-1]
    arr_id = t.get("arrival_airport", {}).get("id", "")
    arr_t = t.get("arrival_airport", {}).get("time", "").split(" ")[-1]
    num = t.get("flight_number", "")
    detalhes_lista.append(f"{dep_id} ({dep_t}) → {arr_id} ({arr_t}) [{num}]")

  return {
      "origem": origem,
      "cia": cia,
      "escalas": escalas,
      "hora_saida": hora_saida or "N/D",
      "hora_chegada": hora_chegada or "N/D",
      "voos_codigos": voos_str,
      "resumo_trechos": " | ".join(detalhes_lista),
  }


def gerar_link_google_flights(
    origem: str,
    destino: str,
    ida: str,
    volta: str,
    cia: str = "",
    hora_saida: str = "",
    apenas_direto: bool = False,
) -> str:
  """Gera um link clicável direto para o Google Flights com data, cia, horário e passageiros."""
  filtro_direto = " nonstop" if apenas_direto else ""
  filtro_cia = (
      f" on {cia}" if cia and cia not in ("N/A", "Não informada") else ""
  )
  filtro_hora = ""
  if hora_saida and ":" in hora_saida:
    hora_int = int(hora_saida.split(":")[0])
    if 5 <= hora_int < 12:
      filtro_hora = " morning"
    elif 12 <= hora_int < 18:
      filtro_hora = " afternoon"
    else:
      filtro_hora = " evening"

  consulta = (
      f"Flights from {origem} to {destino} on {ida} returning {volta}"
      f"{filtro_cia}{filtro_direto}{filtro_hora} for {ADULTOS} adults"
      f" {CRIANCAS} child"
  )
  return f"https://www.google.com/travel/flights?q={quote(consulta)}&curr=BRL&hl=pt-BR"


def carregar_historico() -> dict:
  if ARQUIVO_HISTORICO.exists():
    return json.loads(ARQUIVO_HISTORICO.read_text(encoding="utf-8"))
  return {}


def salvar_historico(historico: dict) -> None:
  ARQUIVO_HISTORICO.write_text(
      json.dumps(historico, indent=2, ensure_ascii=False), encoding="utf-8"
  )


def analisar_tendencia(registros: list[dict], preco_atual: float) -> str:
  """Analisa histórico recente para identificar tendência de queda."""
  if len(registros) < 2:
    return "Primeira coleta desta rota"

  precos_anteriores = [r["preco"] for r in registros[-5:]]
  media_recente = sum(precos_anteriores) / len(precos_anteriores)
  menor_historico = min(r["preco"] for r in registros)

  if preco_atual < menor_historico:
    return "🏆 Menor preço histórico registrado!"
  elif preco_atual < media_recente * 0.96:
    return f"📉 Tendência de queda (média recente: R$ {media_recente:,.2f})"
  elif preco_atual > media_recente * 1.04:
    return f"📈 Acima da média recente (R$ {media_recente:,.2f})"
  return "➖ Estável em relação à média"


def formatar_data_br(data_iso: str) -> str:
  return datetime.strptime(data_iso, "%Y-%m-%d").strftime("%d/%m/%Y")


def main() -> None:
  api_key = os.environ["SERPAPI_KEY"].strip()
  historico = carregar_historico()
  agora_str = datetime.now().strftime("%Y-%m-%d %H:%M")

  resultados_coletados = []
  creditos_usados = 0

  # 1. Varredura otimizada: 6 requisições por execução
  for ida in DATAS_IDA:
    for volta in DATAS_VOLTA:
      if not (ida <= "2027-08-13" and volta >= "2027-08-16"):
        continue

      params = {
          "engine": "google_flights",
          "departure_id": ORIGENS_BUSCA,
          "arrival_id": DESTINO,
          "outbound_date": ida,
          "return_date": volta,
          "type": "1",
          "currency": "BRL",
          "hl": "pt",
          "gl": "br",
          "adults": ADULTOS,
          "children": CRIANCAS,
          "children_ages": IDADE_CRIANCAS,
          "bags": BAGAGEM_MAO,
          "api_key": api_key,
      }

      try:
        dados = consultar_serpapi(params, tentativas=3)
        creditos_usados += 1
      except Exception as e:
        print(f"Falha ao consultar {ida} a {volta}: {e}")
        continue

      url_serpapi_nativa = dados.get("search_metadata", {}).get(
          "google_flights_url", ""
      )
      todos_voos = (dados.get("best_flights") or []) + (
          dados.get("other_flights") or []
      )
      voos_validos = [v for v in todos_voos if "price" in v]

      if not voos_validos:
        continue

      for origem_filtro in ["GRU", "CGH"]:
        voos_aeroporto = [
            v
            for v in voos_validos
            if extrair_detalhes_voo(v)["origem"] == origem_filtro
        ]
        if not voos_aeroporto:
          continue

        diretos = [
            v for v in voos_aeroporto if len(v.get("flights", [])) == 1
        ]
        conexoes = [
            v for v in voos_aeroporto if len(v.get("flights", [])) > 1
        ]

        for categoria, lista_voos in [
            ("Direto", diretos),
            ("Conexão", conexoes),
        ]:
          if not lista_voos:
            continue

          melhor_voo = min(lista_voos, key=lambda v: float(v["price"]))
          preco = float(melhor_voo["price"])
          detalhes = extrair_detalhes_voo(melhor_voo)

          chave_rota = f"{origem_filtro}_{DESTINO}_{ida}_{volta}_{categoria}"
          registros_anteriores = historico.get(chave_rota, [])
          ultimo_preco = (
              registros_anteriores[-1]["preco"]
              if registros_anteriores
              else None
          )

          tendencia = analisar_tendencia(registros_anteriores, preco)

          registros_anteriores.append({
              "data_coleta": agora_str,
              "preco": preco,
              "cia": detalhes["cia"],
              "escalas": detalhes["escalas"],
              "voos": detalhes["voos_codigos"],
              "horario_ida": (
                  f"{detalhes['hora_saida']} - {detalhes['hora_chegada']}"
              ),
          })
          historico[chave_rota] = registros_anteriores

          resultados_coletados.append({
              "chave": chave_rota,
              "origem": origem_filtro,
              "ida": ida,
              "volta": volta,
              "categoria": categoria,
              "preco": preco,
              "ultimo_preco": ultimo_preco,
              "cia": detalhes["cia"],
              "escalas": detalhes["escalas"],
              "hora_saida": detalhes["hora_saida"],
              "hora_chegada": detalhes["hora_chegada"],
              "voos_codigos": detalhes["voos_codigos"],
              "resumo_trechos": detalhes["resumo_trechos"],
              "url_serpapi": url_serpapi_nativa,
              "booking_token": melhor_voo.get("booking_token", ""),
              "tendencia": tendencia,
          })

  salvar_historico(historico)

  if not resultados_coletados:
    print(f"Nenhum voo encontrado. Créditos usados: {creditos_usados}")
    return

  # 2. Campeões da rodada
  campeao_geral = min(resultados_coletados, key=lambda x: x["preco"])

  # 2.1 Consulta os preços exatos por site seguro (Cia Aérea, Decolar, Expedia, Booking, etc.)
  agencias = buscar_agencias_seguras(
      api_key=api_key,
      origem=campeao_geral["origem"],
      destino=DESTINO,
      ida=campeao_geral["ida"],
      volta=campeao_geral["volta"],
      booking_token=campeao_geral["booking_token"],
  )
  if agencias:
    creditos_usados += 1

  # 2.2 Consulta GDS Amadeus (caso configurado nos Secrets)
  resultado_amadeus = consultar_amadeus(
      origem=campeao_geral["origem"],
      destino=DESTINO,
      ida=campeao_geral["ida"],
      volta=campeao_geral["volta"],
  )

  voos_diretos = [
      r for r in resultados_coletados if r["categoria"] == "Direto"
  ]
  voos_conexao = [
      r for r in resultados_coletados if r["categoria"] == "Conexão"
  ]
  voos_gru = [r for r in resultados_coletados if r["origem"] == "GRU"]
  voos_cgh = [r for r in resultados_coletados if r["origem"] == "CGH"]

  melhor_direto = (
      min(voos_diretos, key=lambda x: x["preco"]) if voos_diretos else None
  )
  melhor_conexao = (
      min(voos_conexao, key=lambda x: x["preco"]) if voos_conexao else None
  )
  melhor_gru = min(voos_gru, key=lambda x: x["preco"]) if voos_gru else None
  melhor_cgh = min(voos_cgh, key=lambda x: x["preco"]) if voos_cgh else None

  menor_preco_rodada = campeao_geral["preco"]
  if agencias:
    menor_preco_rodada = min(menor_preco_rodada, agencias[0]["preco"])
  if resultado_amadeus:
    menor_preco_rodada = min(menor_preco_rodada, resultado_amadeus["preco"])

  atingiu_alvo = menor_preco_rodada <= PRECO_ALVO

  # 3. Gera link filtrado com aeroporto, datas, cia aérea, turno do horário e passageiros
  link_compra = gerar_link_google_flights(
      origem=campeao_geral["origem"],
      destino=DESTINO,
      ida=campeao_geral["ida"],
      volta=campeao_geral["volta"],
      cia=campeao_geral["cia"],
      hora_saida=campeao_geral["hora_saida"],
      apenas_direto=(campeao_geral["categoria"] == "Direto"),
  )

  # 4. Formatação da mensagem
  diff_texto = ""
  if campeao_geral["ultimo_preco"] is not None:
    diff = campeao_geral["preco"] - campeao_geral["ultimo_preco"]
    if diff < 0:
      diff_texto = (
          f" (📉 <b>-R$ {abs(diff):,.2f}</b> vs. última busca de R$"
          f" {campeao_geral['ultimo_preco']:,.2f})"
      )
    elif diff > 0:
      diff_texto = (
          f" (📈 <b>+R$ {diff:,.2f}</b> vs. última busca de R$"
          f" {campeao_geral['ultimo_preco']:,.2f})"
      )
    else:
      diff_texto = " (➖ Mesmo valor da última busca)"

  # Bloco de sites seguros e agências oficiais
  bloco_sites = ""
  if agencias or resultado_amadeus:
    bloco_sites = "\n🏪 <b>Onde emitir (Sites Verificados - 3 pax):</b>\n"
    for ag in agencias:
      selo = "✈️ Cia Oficial" if ag["oficial"] else "🛡️ Agência"
      bloco_sites += (
          f"• {selo} <b>{ag['vendedor']}:</b> R$ {ag['preco']:,.2f}\n"
      )
    if resultado_amadeus:
      bloco_sites += (
          f"• 🌐 <b>Sistema GDS ({resultado_amadeus['cia']}):</b> R$"
          f" {resultado_amadeus['preco']:,.2f}\n"
      )

  status_alvo = (
      "\n🔥 <b>PREÇO-ALVO ATINGIDO!</b>"
      if atingiu_alvo
      else f"\n🎯 Alvo configurado: R$ {PRECO_ALVO:,.2f}"
  )

  bloco_comparativo = "\n📊 <b>Comparativo desta rodada (Google Flights):</b>\n"
  if melhor_direto:
    bloco_comparativo += (
        f"• <b>Melhor Direto:</b> R$ {melhor_direto['preco']:,.2f}"
        f" ({melhor_direto['origem']}, {formatar_data_br(melhor_direto['ida'])} às"
        f" {melhor_direto['hora_saida']} → volta {formatar_data_br(melhor_direto['volta'])} -"
        f" {melhor_direto['cia']})\n"
    )
  if melhor_conexao:
    bloco_comparativo += (
        f"• <b>Melhor c/ Conexão:</b> R$ {melhor_conexao['preco']:,.2f}"
        f" ({melhor_conexao['origem']}, {formatar_data_br(melhor_conexao['ida'])} às"
        f" {melhor_conexao['hora_saida']} → volta {formatar_data_br(melhor_conexao['volta'])} -"
        f" {melhor_conexao['cia']})\n"
    )
  if melhor_gru or melhor_cgh:
    txt_gru = f"R$ {melhor_gru['preco']:,.2f}" if melhor_gru else "N/D"
    txt_cgh = f"R$ {melhor_cgh['preco']:,.2f}" if melhor_cgh else "N/D"
    bloco_comparativo += f"• <b>GRU vs CGH:</b> GRU {txt_gru} | CGH {txt_cgh}\n"

  cabecalho = (
      "🚨 <b>OFERTA ALVO: SP → Santiago (SCL)</b>"
      if atingiu_alvo
      else f"✈️ <b>Resumo Diário: SP → Santiago ({DESTINO})</b>"
  )

  link_exato_api = (
      f'\n🌐 <a href="{campeao_geral["url_serpapi"]}">Ver busca original exata</a>'
      if campeao_geral["url_serpapi"]
      else ""
  )

  mensagem = (
      f"{cabecalho}\n"
      f"👨‍👩‍👧 <b>{ADULTOS} adultos + {CRIANCAS} criança ({IDADE_CRIANCAS} anos)</b>"
      " | 🧳 Bagagem de mão incl.\n"
      "✅ <i>Dias 14 e 15/08/2027 garantidos em Santiago</i>\n\n"
      "🏆 <b>MELHOR OFERTA DO DIA:</b>\n"
      f"🛫 Aeroporto: <b>{campeao_geral['origem']} → {DESTINO}</b>\n"
      f"📅 Ida: <b>{formatar_data_br(campeao_geral['ida'])}</b> ({campeao_geral['hora_saida']} → {campeao_geral['hora_chegada']})\n"
      f"📅 Volta: <b>{formatar_data_br(campeao_geral['volta'])}</b>\n"
      f"✈️ Voo(s) Ida: <b>{campeao_geral['resumo_trechos']}</b>\n"
      f"💰 Total (3 pax): <b>R$ {campeao_geral['preco']:,.2f}</b>{diff_texto}\n"
      f"🏢 Cia: {campeao_geral['cia']} ({campeao_geral['categoria']})\n"
      f"📈 Tendência: {campeao_geral['tendencia']}"
      f"{bloco_sites}"
      f"{status_alvo}\n"
      f"{bloco_comparativo}\n"
      f'🔗 <a href="{link_compra}">Comprar esta oferta (Datas + Cia + Horário)</a>'
      f"{link_exato_api}"
  )

  enviar_telegram(mensagem)
  print(
      f"[{agora_str}] Resumo enviado! Menor preço: R$"
      f" {menor_preco_rodada:,.2f} | Créditos usados: {creditos_usados}"
  )


if __name__ == "__main__":
  main()
