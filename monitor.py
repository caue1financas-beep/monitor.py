from datetime import datetime
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import quote
import requests

# Tenta importar o Playwright (opcional, caso ainda não esteja instalado)
try:
  from playwright.sync_api import sync_playwright

  PLAYWRIGHT_DISPONIVEL = True
except ImportError:
  PLAYWRIGHT_DISPONIVEL = False

# --- CONFIGURAÇÕES OTIMIZADAS PARA PLANO GRATUITO (250 buscas/mês) ---
ORIGENS_BUSCA = "GRU,CGH"
DESTINO = "SCL"

# 3 idas x 2 voltas = 6 buscas/dia (~186 buscas/mês, sobram 64 créditos de margem)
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


def gerar_link_vaidepromo(
    origem: str, destino: str, ida: str, volta: str
) -> str:
  """Fallback seguro para a página de passagens aéreas do Vai de Promo."""
  return "https://www.vaidepromo.com.br/passagens-aereas/"


def consultar_vaidepromo(
    origem: str, destino: str, ida: str, volta: str
) -> dict | None:
  """Abre a home do Vai de Promo, preenche a busca e extrai o preço e o link real."""
  url_fallback = gerar_link_vaidepromo(origem, destino, ida, volta)
  if not PLAYWRIGHT_DISPONIVEL:
    return {
        "preco": None,
        "url": url_fallback,
        "status": "Playwright não instalado",
    }

  try:
    with sync_playwright() as p:
      browser = p.chromium.launch(
          headless=True,
          args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
      )
      context = browser.new_context(
          user_agent=(
              "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
          ),
          viewport={"width": 1366, "height": 768},
          locale="pt-BR",
      )
      page = context.new_page()
      page.goto(
          "https://www.vaidepromo.com.br/",
          wait_until="networkidle",
          timeout=45000,
      )
      page.wait_for_timeout(3000)

      # 1. Preenche Origem (GRU ou CGH)
      campo_origem = page.locator("input").nth(0)
      campo_origem.click()
      campo_origem.fill(origem)
      page.wait_for_timeout(1500)
      page.keyboard.press("ArrowDown")
      page.keyboard.press("Enter")

      # 2. Preenche Destino (SCL)
      campo_destino = page.locator("input").nth(1)
      campo_destino.click()
      campo_destino.fill(destino)
      page.wait_for_timeout(1500)
      page.keyboard.press("ArrowDown")
      page.keyboard.press("Enter")

      # 3. Preenche Datas (formato DD/MM/AAAA)
      ida_br = datetime.strptime(ida, "%Y-%m-%d").strftime("%d/%m/%Y")
      volta_br = datetime.strptime(volta, "%Y-%m-%d").strftime("%d/%m/%Y")

      inputs = page.locator("input")
      if inputs.count() >= 4:
        inputs.nth(2).fill(ida_br)
        inputs.nth(3).fill(volta_br)

      # 4. Clica no botão de buscar voos
      botao_buscar = page.get_by_role(
          "button", name=re.compile("Encontrar|Buscar|Pesquisar", re.I)
      ).first
      botao_buscar.click()

      # Aguarda o redirecionamento e carregamento dos resultados
      page.wait_for_timeout(18000)
      url_real = page.url
      texto_pagina = page.inner_text("body")
      browser.close()

      # 5. Extrai os valores em Reais
      valores_encontrados = re.findall(
          r"R\$\s*(\d{1,3}(?:\.\d{3})*(?:,\d{2})?)", texto_pagina
      )
      precos_validos = []
      for val_str in valores_encontrados:
        num = float(val_str.replace(".", "").replace(",", "."))
        if 2000.0 <= num <= 25000.0:
          precos_validos.append(num)

      url_final = (
          url_real
          if url_real != "https://www.vaidepromo.com.br/"
          else url_fallback
      )

      if precos_validos:
        return {
            "preco": min(precos_validos),
            "url": url_final,
            "status": "OK",
        }
      return {
          "preco": None,
          "url": url_final,
          "status": "Sem valores capturados na tela",
      }
  except Exception as e:
    return {"preco": None, "url": url_fallback, "status": f"Erro: {e}"}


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
              "tendencia": tendencia,
          })

  salvar_historico(historico)

  if not resultados_coletados:
    print(f"Nenhum voo encontrado. Créditos usados: {creditos_usados}")
    return

  # 2. Campeões da rodada (Google Flights)
  campeao_geral = min(resultados_coletados, key=lambda x: x["preco"])

  # 2.1 Consulta Vai de Promo na mesma combinação campeã (origem/ida/volta) para comparar preço
  resultado_vdp = consultar_vaidepromo(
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
  if resultado_vdp and resultado_vdp.get("preco"):
    menor_preco_rodada = min(menor_preco_rodada, resultado_vdp["preco"])

  atingiu_alvo = menor_preco_rodada <= PRECO_ALVO

  # 3. Gera links de compra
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

  # Bloco específico do Vai de Promo
  if resultado_vdp and resultado_vdp.get("preco"):
    preco_vdp = resultado_vdp["preco"]
    diff_vdp = preco_vdp - campeao_geral["preco"]
    comp_vdp = (
        f"🔥 <b>R$ {abs(diff_vdp):,.2f} mais barato</b> que Google Flights!"
        if diff_vdp < 0
        else f"R$ {diff_vdp:,.2f} acima do Google Flights"
    )
    bloco_vdp = (
        f"\n🏷️ <b>Vai de Promo ({campeao_geral['origem']} → {DESTINO}):</b> "
        f"<b>R$ {preco_vdp:,.2f}</b> ({comp_vdp})\n"
    )
  else:
    motivo = resultado_vdp["status"] if resultado_vdp else "Indisponível"
    print(f"[Vai de Promo] {motivo}")
    bloco_vdp = (
        f"\n🏷️ <b>Vai de Promo:</b> Não foi possível ler o valor"
        f" automaticamente (verifique no link abaixo)\n"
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
      f'\n🌐 <a href="{campeao_geral["url_serpapi"]}">Ver busca original no Google Flights</a>'
      if campeao_geral["url_serpapi"]
      else ""
  )

  link_vdp_html = (
      f'\n🎟️ <a href="{resultado_vdp["url"]}">Ver no Vai de Promo</a>'
      if resultado_vdp and resultado_vdp.get("url")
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
      f"💰 Total Google Flights (3 pax): <b>R$ {campeao_geral['preco']:,.2f}</b>{diff_texto}\n"
      f"🏢 Cia: {campeao_geral['cia']} ({campeao_geral['categoria']})\n"
      f"📈 Tendência: {campeao_geral['tendencia']}"
      f"{bloco_vdp}"
      f"{status_alvo}\n"
      f"{bloco_comparativo}\n"
      f'🔗 <a href="{link_compra}">Comprar no Google Flights (Datas + Cia + Horário)</a>'
      f"{link_vdp_html}"
      f"{link_exato_api}"
  )

  enviar_telegram(mensagem)
  print(
      f"[{agora_str}] Resumo enviado! Menor preço: R$"
      f" {menor_preco_rodada:,.2f} | Créditos usados: {creditos_usados}"
  )


if __name__ == "__main__":
  main()
