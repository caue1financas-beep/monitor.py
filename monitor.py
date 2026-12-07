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


def buscar_opcoes_compra(
    api_key: str,
    base_params: dict,
    voo: dict,
    link_padrao: str,
    cia_padrao: str,
) -> tuple[str, str]:
  """Busca o local mais barato para compra e o link direto via booking_token/departure_token."""
  try:
    booking_token = voo.get("booking_token")

    # Em voos de ida e volta, a primeira busca costuma trazer o departure_token
    if not booking_token and voo.get("departure_token"):
      params_volta = {**base_params, "departure_token": voo["departure_token"]}
      r_volta = requests.get(
          "https://serpapi.com/search.json", params=params_volta, timeout=30
      )
      if r_volta.ok:
        dados_volta = r_volta.json()
        voos_volta = (
            dados_volta.get("best_flights")
            or dados_volta.get("other_flights")
            or []
        )
        if voos_volta:
          melhor_volta = min(
              voos_volta, key=lambda v: v.get("price", float("inf"))
          )
          booking_token = melhor_volta.get("booking_token")

    if booking_token:
      params_compra = {**base_params, "booking_token": booking_token}
      r_compra = requests.get(
          "https://serpapi.com/search.json", params=params_compra, timeout=30
      )
      if r_compra.ok:
        dados_compra = r_compra.json()
        opcoes = dados_compra.get("booking_options", [])
        if opcoes:
          # Pega a opção de menor preço (cada item tem 'together' ou 'departing')
          melhor_opcao = min(
              opcoes,
              key=lambda o: o.get("together", o.get("departing", {})).get(
                  "price", float("inf")
              ),
          )
          detalhe = melhor_opcao.get(
              "together", melhor_opcao.get("departing", {})
          )
          local = detalhe.get("book_with") or cia_padrao
          req_compra = detalhe.get("booking_request", {})
          url_compra = req_compra.get("url") or link_padrao
          return local, url_compra
  except Exception:
    pass

  return f"{cia_padrao} / Google Flights", link_padrao


def buscar_menor_preco() -> dict | None:
  api_key = os.environ["SERPAPI_KEY"].strip()
  params = {
      "engine": "google_flights",
      "departure_id": ORIGEM,
      "arrival_id": DESTINO,
      "outbound_date": DATA_IDA,
      "return_date": DATA_VOLTA,
      "type": "1",  # 1 = Ida e volta
      "currency": "BRL",
      "hl": "pt",
      "gl": "br",
      "adults": ADULTOS,
      "children": CRIANCAS,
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

  # Junta best_flights e other_flights para não perder nenhuma tarifa menor
  todos_voos = (dados.get("best_flights") or []) + (
      dados.get("other_flights") or []
  )
  voos_com_preco = [v for v in todos_voos if "price" in v]

  if not voos_com_preco:
    return None

  melhor = min(voos_com_preco, key=lambda v: float(v["price"]))
  trechos = melhor.get("flights", [])
  cia = trechos[0].get("airline", "Companhia não informada") if trechos else ""
  escalas = max(0, len(trechos) - 1)

  local_compra, link_compra = buscar_opcoes_compra(
      api_key=api_key,
      base_params=params,
      voo=melhor,
      link_padrao=link_google_flights,
      cia_padrao=cia,
  )

  return {
      "preco": float(melhor["price"]),
      "cia": cia,
      "escalas": escalas,
      "local_compra": local_compra,
      "link_compra": link_compra,
      "link_busca": link_google_flights,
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
        f"⚠️ Não encontrei voos para <b>{ORIGEM} → {DESTINO}</b> ({DATA_IDA} a"
        f" {DATA_VOLTA})."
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
      f"🏢 Companhia: {resultado['cia']} ({texto_escalas})\n"
      f"🛒 Onde comprar: <b>{resultado['local_compra']}</b>"
      f"{variacao}"
      f"{status_alvo}\n\n"
      f"🔗 <a href=\"{resultado['link_compra']}\">Ir direto para a compra</a>\n"
      f"🔎 <a href=\"{resultado['link_busca']}\">Ver todas as opções no Google Flights</a>"
  )
  enviar_telegram(mensagem)


if __name__ == "__main__":
  main()
