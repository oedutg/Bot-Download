# Referência de código da VPS (2026-12-06)

Este snapshot de revisão foi reconstruído dos arquivos fornecidos da VPS sobre
a base `cecfade9805fd9689a060657777fe9e7ac9af52f`. Ele preserva os arquivos
exclusivos da base: o fato de um teste ou script não estar na VPS não é motivo
para removê-lo do repositório.

- Catálogos incluídos: português, inglês, espanhol, alemão, italiano e árabe.
- Inclui mudanças operacionais do TikTok, Facebook, Kwai, YouTube, X e menus,
  conforme o pacote fornecido.
- Conserva `curl_cffi` nas dependências, pois Kwai e Reddit ainda o importam.
- O Deezer usa a sessão local do deemix ou a variável `DEEZER_ARL`. A
  implementação privada da VPS não foi copiada e não há valor de sessão aqui.
- Os scripts do navegador auxiliar para Facebook vieram da branch de revisão
  do recurso. Não carregam nem substituem o navegador ou a sessão da VPS.
- Não inclui `.env`, cookies, perfis, credenciais ou estado e mídias de execução.
  A regra de ignore não substitui a revisão antes de qualquer commit.

## Limites de validação

Snapshot para comparar e revisar, não para instalar na VPS nem mesclar
diretamente na `main`. No primeiro comparativo do pacote completo, 65 testes
antes falhos passaram e 44 passaram a falhar. Revisar separadamente envio
compartilhado e antispam, Facebook, Kwai, Pinterest e SoundCloud; não substituir
testes da base apenas para aprovar o snapshot. A suíte da `main` já apresentava
falhas antes da importação. Nenhuma credencial real foi usada nos testes locais.
