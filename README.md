# Monitoramento JP

Sistema 100% gratuito, open source e rodando **24h na nuvem** via GitHub Actions (com PC e celular desligados). **Nada publica sem aprovação.**

## As 7 Etiquetas

1. **📄 DIÁRIO OFICIAL JUNQ / DRACENA** — somente portais oficiais de Dracena e Junqueirópolis, sempre com link oficial e data.
2. **🏛️ PREFEITO JUNQ / VEREADORES JUNQ / PREFEITO DRACENA** — portais oficiais das Prefeituras e Câmara Municipal, sempre com rótulo claro do assunto. Você pode adicionar o nome exato do prefeito em `config.json` (`etiqueta_prefeito_vereadores`).
3. **🚨 ALERTA CIVIL — TOPO DA FILA** — somente INMET e Defesa Civil oficiais (códigos IBGE de Dracena e Junqueirópolis), nunca rumor. Sempre aparece no **topo da fila**.
4. **🌧️ CHUVA CHEGANDO — JUNQ / DRACENA** — previsão Open-Meteo, sempre informando *"previsão de chuva em cerca de 40 min"* (nunca *"vai chover"*), com aviso de que previsão pode errar.
5. **💨 VENTO CHEGANDO — JUNQ / DRACENA** — previsão Open-Meteo, sempre com velocidade e rajadas em km/h e aviso de que previsão pode errar.
6. **⚠️ NOTÍCIA RUIM — PARA REVISAR** — (somente notícias dos sites OFICIAIS da Prefeitura/Câmara; Google News removido em 13/12/2026) somente por palavras-chave configuráveis em `config.json`, sempre com o rótulo **PARA REVISAR**, nunca publica sozinho.
7. **🩺 COVID NA ALTA PAULISTA** — somente dado oficial de saúde (Fundação SEADE / SES-SP), só fala *"aumento"* quando o número oficial subir, sempre com data oficial do dado e aviso de possível atraso.

## Como aprovar no Telegram

Toda mensagem enviada no grupo **MONITORAMENTO JP** traz fonte, data e 3 botões exclusivos para o administrador (`owner_id: 551453458`):
- **✅ Aprovar** — marca como aprovado e gera o texto pronto.
- **❌ Ignorar** — descarta da fila.
- **✏️ Editar** — permite corrigir o texto respondendo com `/editar <ID> <novo texto>`.
- Digite **`/fila`** no grupo para ver os itens pendentes (Alerta Civil sempre no topo).
