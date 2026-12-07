import json
import os
from pathlib import Path
import time
import requests

ORIGEM = "GRU"
DESTINO = "SCL"
DATA_IDA = "2027-08-10"
DATA_VOLTA = "2027-08-16"
ADULTOS = 2
CRIANCAS = 1
PRECO_ALVO = 5400.0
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


def buscar_onde_comprar(
    base_params: dict, voo: dict, link_padrao: str, cia_padrao: str
) -> tuple[str, str]:
  """Só consome créditos extras quando o preço cai ou atinge o alvo."""
  try:
    booking_token = voo.get("booking_token")
    if not booking_token and voo.get("departure_token"):
      dados_volta = consultar_serpapi(
          {**base_params, "departure_token": voo["departure_token"]},
          tentativas=2,
      )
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
      dados_compra = consultar_serpapi(
          {**base_params, "booking_token": booking_token},
          tentativas=2,
      )
      opcoes = dados_compra.get("booking_options", [])
      if opcoes:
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
        url_compra = detalhe.get("booking_request", {}).get("url", link_padrao)
        return local, url_compra
  except Exception:
    pass

  return f"{cia_padrao} / Google Flights", link_padrao


def carregar_ultimo_preco() -> float | None:
  if ARQUIVO_ESTADO.exists():
    return json.loads(ARQUIVO_ESTADO.read_text(encoding="utf-8")).get("preco")
  return None


def salvar_ultimo_preco(preco: float) -> None:
  ARQUIVO_ESTADO.write_text(
      json.dumps({"preco": preco}, indent=2), encoding="utf-8"
  )


def main() -> None:
  api_key = os.environ["SERPAPI_KEY"].strip()
  params = {
      "engine": "google_flights",
      "departure_id": ORIGEM,
      "arrival_id": DESTINO,
      "outbound_date": DATA_IDA,
      "return_date": DATA_VOLTA,
      "type": "1",
      "currency": "BRL",
      "hl": "pt",
      "gl": "br",
      "adults": ADULTOS,
      "children": CRIANCAS,
      "api_key": api_key,
  }

  try:
    dados = consultar_serpapi(params, tentativas=3)
  except Exception:
    print("SerpApi demorou a responder após 3 tentativas. Tentará novamente no próximo horário.")
    return

  link_google_flights = dados.get("search_metadata", {}).get(
      "google_flights_url",
      f"https://www.google.com/travel/flights?q=Flights%20to%20{DESTINO}%20from%20{ORIGEM}%20on%20{DATA_IDA}%20through%20{DATA_VOLTA}",
  )

  todos_voos = (dados.get("best_flights") or []) + (
      dados.get("other_flights") or []
  )
  voos_com_preco = [v for v in todos_voos if "price" in v]

  if not voos_com_preco:
    enviar_telegram(
        f"⚠️ Não encontrei voos para <b>{ORIGEM} → {DESTINO}</b> ({DATA_IDA} a"
        f" {DATA_VOLTA})."
    )
    return

  melhor = min(voos_com_preco, key=lambda v: float(v["price"]))
  preco = float(melhor["price"])
  trechos = melhor.get("flights", [])
  cia = trechos[0].get("airline", "Companhia não informada") if trechos else ""
  escalas = max(0, len(trechos) - 1)

  ultimo = carregar_ultimo_preco()
  salvar_ultimo_preco(preco)

  caiu_preco = (ultimo is not None and preco < ultimo) or (preco <= PRECO_ALVO)
  if caiu_preco:
    local_compra, link_compra = buscar_onde_comprar(
        params, melhor, link_google_flights, cia
    )
  else:
    local_compra = f"{cia} / Google Flights"
    link_compra = link_google_flights

  variacao = ""
  if ultimo is not None:
    diff = preco - ultimo
    if diff < 0:
      variacao = f"\n📉 Caiu <b>R$ {abs(diff):,.2f}</b> desde a última busca!"
    elif diff > 0:
      variacao = f"\n📈 Subiu R$ {diff:,.2f} desde a última busca."

  texto_escalas = "Direto" if escalas == 0 else f"{escalas} parada(s)"
  status_alvo = (
      "\n🔥 <b>Abaixo do seu preço-alvo!</b>" if preco <= PRECO_ALVO else ""
  )

  mensagem = (
      f"✈️ <b>Monitor SP → Chile (Ida e Volta)</b>\n"
      f"👨‍👩‍👧 Passageiros: <b>{ADULTOS} adultos + {CRIANCAS} criança (8 anos)</b>\n"
      f"📅 Ida: <b>10/08/2027</b> | Volta: <b>16/08/2027</b>\n"
      f"💰 Menor preço total: <b>R$ {preco:,.2f}</b>\n"
      f"🏢 Companhia: {cia} ({texto_escalas})\n"
      f"🛒 Onde comprar: <b>{local_compra}</b>"
      f"{variacao}"
      f"{status_alvo}\n\n"
      f'🔗 <a href="{link_compra}">Abrir oferta / Comprar passagem</a>'
  )
  enviar_telegram(mensagem)


if __name__ == "__main__":
  main()
