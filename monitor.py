from datetime import datetime
import json
import os
from pathlib import Path
import time
import requests

# --- CONFIGURAÇÕES OTIMIZADAS PARA PLANO GRATUITO (250 buscas/mês) ---
# Busca GRU e CGH juntos na mesma requisição (economiza 50% dos créditos!)
ORIGENS_BUSCA = "GRU,CGH"
DESTINO = "SCL"

# 3 idas x 2 voltas = 6 buscas/dia (~186 buscas/mês, sobram 64 créditos de margem)
# Todas garantem os dias 14 e 15/08/2027 inteiros em Santiago
DATAS_IDA = ["2027-08-11", "2027-08-12", "2027-08-13"]
DATAS_VOLTA = ["2027-08-16", "2027-08-17"]

ADULTOS = 2
CRIANCAS = 1
IDADE_CRIANCAS = "8"
BAGAGEM_MAO = 1  # 1 = considera bagagem de mão no preço final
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


def buscar_onde_comprar(
    base_params: dict, voo: dict, link_padrao: str, cia_padrao: str
) -> tuple[str, str]:
  """Só consome créditos extras quando há queda real ou preço-alvo atingido."""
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


def extrair_aeroporto_origem(voo: dict) -> str:
  """Identifica se o voo específico saiu de GRU ou CGH."""
  trechos = voo.get("flights", [])
  if trechos:
    return trechos[0].get("departure_airport", {}).get("id", "GRU/CGH")
  return "GRU/CGH"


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

      link_gf = dados.get("search_metadata", {}).get(
          "google_flights_url",
          f"https://www.google.com/travel/flights?q=Flights%20to%20{DESTINO}%20from%20SAO%20on%20{ida}%20through%20{volta}",
      )

      todos_voos = (dados.get("best_flights") or []) + (
          dados.get("other_flights") or []
      )
      voos_validos = [v for v in todos_voos if "price" in v]

      if not voos_validos:
        continue

      # Agrupa resultados retornados por Aeroporto (GRU/CGH) e Tipo (Direto/Conexão)
      for origem_filtro in ["GRU", "CGH"]:
        voos_aeroporto = [
            v
            for v in voos_validos
            if extrair_aeroporto_origem(v) == origem_filtro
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
          trechos = melhor_voo.get("flights", [])
          cia = (
              trechos[0].get("airline", "N/A") if trechos else "Não informada"
          )
          escalas = max(0, len(trechos) - 1)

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
              "cia": cia,
              "escalas": escalas,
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
              "cia": cia,
              "escalas": escalas,
              "tendencia": tendencia,
              "voo_obj": melhor_voo,
              "params": params,
              "link_gf": link_gf,
          })

  salvar_historico(historico)

  if not resultados_coletados:
    print(f"Nenhum voo encontrado. Créditos usados: {creditos_usados}")
    return

  # 2. Campeões da rodada
  campeao_geral = min(resultados_coletados, key=lambda x: x["preco"])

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

  # 3. Filtro Anti-Spam
  teve_queda_campeao = (
      campeao_geral["ultimo_preco"] is not None
      and campeao_geral["preco"] < campeao_geral["ultimo_preco"]
  )
  primeira_execucao = campeao_geral["ultimo_preco"] is None
  atingiu_alvo = campeao_geral["preco"] <= PRECO_ALVO

  teve_queda_direto = (
      melhor_direto is not None
      and melhor_direto["ultimo_preco"] is not None
      and melhor_direto["preco"] < melhor_direto["ultimo_preco"]
  )

  if not (
      teve_queda_campeao
      or primeira_execucao
      or atingiu_alvo
      or teve_queda_direto
  ):
    print(
        f"[{agora_str}] Sem novidades. Menor preço: R$"
        f" {campeao_geral['preco']:,.2f} | Créditos gastos hoje:"
        f" {creditos_usados}"
    )
    return

  # 4. Busca onde comprar apenas quando há queda ou meta batida
  local_compra, link_compra = buscar_onde_comprar(
      campeao_geral["params"],
      campeao_geral["voo_obj"],
      campeao_geral["link_gf"],
      campeao_geral["cia"],
  )

  # 5. Formatação da mensagem
  diff_texto = ""
  if campeao_geral["ultimo_preco"] is not None:
    diff = campeao_geral["preco"] - campeao_geral["ultimo_preco"]
    if diff < 0:
      diff_texto = (
          f" (📉 <b>-R$ {abs(diff):,.2f}</b> vs. última busca de R$"
          f" {campeao_geral['ultimo_preco']:,.2f})"
      )

  status_alvo = (
      "\n🔥 <b>PREÇO-ALVO ATINGIDO!</b>"
      if atingiu_alvo
      else f"\n🎯 Alvo configurado: R$ {PRECO_ALVO:,.2f}"
  )

  bloco_comparativo = "\n📊 <b>Comparativo desta rodada:</b>\n"
  if melhor_direto:
    bloco_comparativo += (
        f"• <b>Melhor Direto:</b> R$ {melhor_direto['preco']:,.2f}"
        f" ({melhor_direto['origem']}, {formatar_data_br(melhor_direto['ida'])} a"
        f" {formatar_data_br(melhor_direto['volta'])} - {melhor_direto['cia']})\n"
    )
  if melhor_conexao:
    bloco_comparativo += (
        f"• <b>Melhor c/ Conexão:</b> R$ {melhor_conexao['preco']:,.2f}"
        f" ({melhor_conexao['origem']}, {formatar_data_br(melhor_conexao['ida'])} a"
        f" {formatar_data_br(melhor_conexao['volta'])} - {melhor_conexao['cia']})\n"
    )
  if melhor_gru or melhor_cgh:
    txt_gru = f"R$ {melhor_gru['preco']:,.2f}" if melhor_gru else "N/D"
    txt_cgh = f"R$ {melhor_cgh['preco']:,.2f}" if melhor_cgh else "N/D"
    bloco_comparativo += f"• <b>GRU vs CGH:</b> GRU {txt_gru} | CGH {txt_cgh}\n"

  mensagem = (
      f"✈️ <b>Alerta de Passagens: SP → Santiago ({DESTINO})</b>\n"
      f"👨‍👩‍👧 <b>{ADULTOS} adultos + {CRIANCAS} criança ({IDADE_CRIANCAS} anos)</b>"
      " | 🧳 Bagagem de mão incl.\n"
      "✅ <i>Dias 14 e 15/08/2027 garantidos em Santiago</i>\n\n"
      "🏆 <b>MELHOR OFERTA ENCONTRADA:</b>\n"
      f"🛫 Aeroporto: <b>{campeao_geral['origem']} → {DESTINO}</b>\n"
      f"📅 Ida: <b>{formatar_data_br(campeao_geral['ida'])}</b> | Volta:"
      f" <b>{formatar_data_br(campeao_geral['volta'])}</b>\n"
      f"💰 Total (3 pax): <b>R$ {campeao_geral['preco']:,.2f}</b>{diff_texto}\n"
      f"🏢 Cia: {campeao_geral['cia']} ({campeao_geral['categoria']})\n"
      f"📈 Tendência: {campeao_geral['tendencia']}\n"
      f"🛒 Onde comprar: <b>{local_compra}</b>"
      f"{status_alvo}\n"
      f"{bloco_comparativo}\n"
      f'🔗 <a href="{link_compra}">Abrir oferta / Comprar passagem</a>'
  )

  enviar_telegram(mensagem)


if __name__ == "__main__":
  main()
