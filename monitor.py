import json
import os
from pathlib import Path
import requests

ORIGEM = "GRU"  # ou "SAO" para considerar todos os aeroportos de SP
DESTINO = "SCL"  # Santiago, Chile
DATA_IDA = "2027-08-10"
DATA_VOLTA = "2027-08-16"
ADULTOS = 2
CRIANCAS = 1  # criança de 8 anos (tarifa infantil padrão: 2 a 11 anos)
PRECO_ALVO = 5400.0  # valor total alvo para os 3 passageiros (em BRL)
COMPANHIAS_EXCLUIDAS = "JA"  # JA = JetSMART
TELEGRAM_CHAT_ID_PADRAO = "9111219410"
ARQUIVO_ESTADO = Path("ultimo_preco.json")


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


def buscar_menor_preco() -> dict | None:
  api_key = os.environ["SERPAPI_KEY"].strip()
  params = {
      "engine": "google_flights",
      "departure_id": ORIGEM,
      "arrival_id": DESTINO,
      "outbound_date": DATA_IDA,
      "return_date": DATA_VOLTA,
      "type": "1",  # 1 = Ida e volta (Round trip)
      "currency": "BRL",
      "hl": "pt",
      "gl": "br",
      "adults": ADULTOS,
      "children": CRIANCAS,
      "exclude_airlines": COMPANHIAS_EXCLUIDAS,
      "api_key": api_key,
  }
  resp = requests.get(
      "https://serpapi.com/search.json", params=params, timeout=30
  )
  resp.raise_for_status()
  dados = resp.json()

  link_google_flights = dados.get("search_metadata", {}).get(
      "google_flights_url",
      f"https://www.google.com/travel/flights?q=Flights%20to%20{DESTINO}%20from%20{ORIGEM}%20on%20{DATA_IDA}%20through%20{DATA_VOLTA}",
  )

  todos_voos = dados.get("best_flights") or dados.get("other_flights") or []

  # Filtro extra de segurança para garantir que nenhuma operação JetSMART passe
  voos_filtrados = [
      v
      for v in todos_voos
      if not any(
          "jetsmart" in trecho.get("airline", "").lower()
          for trecho in v.get("flights", [])
      )
  ]

  if not voos_filtrados:
    return None

  melhor = min(voos_filtrados, key=lambda v: v.get("price", float("inf")))
  trechos = melhor.get("flights", [])
  cia = trechos[0].get("airline", "Companhia não informada") if trechos else ""
  escalas = max(0, len(trechos) - 1)

  return {
      "preco": float(melhor["price"]),
      "cia": cia,
      "escalas": escalas,
      "link": link_google_flights,
  }


def carregar_ultimo_preco() -> float | None:
  if ARQUIVO_ESTADO.exists():
    return json.loads(ARQUIVO_ESTADO.read_text(encoding="utf-8")).get("preco")
  return None


def salvar_ultimo_preco(preco: float) -> None:
  ARQUIVO_ESTADO.write_text(
      json.dumps({"preco": preco}, indent=2), encoding="utf-8"
  )


def main() -> None:
  resultado = buscar_menor_preco()
  if not resultado:
    enviar_telegram(
        f"⚠️ Não encontrei voos (sem JetSMART) para <b>{ORIGEM} →"
        f" {DESTINO}</b> ({DATA_IDA} a {DATA_VOLTA})."
    )
    return

  preco = resultado["preco"]
  ultimo = carregar_ultimo_preco()
  salvar_ultimo_preco(preco)

  variacao = ""
  if ultimo is not None:
    diff = preco - ultimo
    if diff < 0:
      variacao = f"\n📉 Caiu <b>R$ {abs(diff):,.2f}</b> desde a última busca!"
    elif diff > 0:
      variacao = f"\n📈 Subiu R$ {diff:,.2f} desde a última busca."

  texto_escalas = (
      "Direto"
      if resultado["escalas"] == 0
      else f"{resultado['escalas']} parada(s)"
  )
  status_alvo = (
      "\n🔥 <b>Abaixo do seu preço-alvo!</b>" if preco <= PRECO_ALVO else ""
  )

  mensagem = (
      f"✈️ <b>Monitor SP → Chile (Ida e Volta)</b>\n"
      f"👨‍👩‍👧 Passageiros: <b>{ADULTOS} adultos + {CRIANCAS} criança (8 anos)</b>\n"
      f"📅 Ida: <b>10/08/2027</b> | Volta: <b>16/08/2027</b>\n"
      f"💰 Menor preço total: <b>R$ {preco:,.2f}</b>\n"
      f"🏢 Companhia: {resultado['cia']} ({texto_escalas})"
      f"{variacao}"
      f"{status_alvo}\n\n"
      f"🔗 <a href=\"{resultado['link']}\">Ver e comprar no Google Flights</a>"
  )
  enviar_telegram(mensagem)


if __name__ == "__main__":
  main()
