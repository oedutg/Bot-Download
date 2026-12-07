# Revisão da consolidação do Bot-Download

Esta branch é uma referência para revisar o código, não uma instrução de deploy. A comparação parte da `main` em `cecfade9805fd9689a060657777fe9e7ac9af52f` e da cópia filtrada da VPS na branch `vps-snapshot-20261206`. Não foi aplicado `git pull`, reset ou restart no servidor em produção.

## O que conferir no diff

- Seis idiomas: português, inglês, espanhol, italiano, alemão e árabe. Confira a navegação de `/start` e `/help` e o destaque de 720p sem alterar a qualidade salva.
- Deezer: o código lê o segredo pela configuração local, sem gravá-lo no repositório. Use uma sessão válida em um ambiente de teste autorizado. A configuração e o estado privados da VPS não fazem parte deste trabalho.
- Facebook: fotos e legendas devem pertencer à publicação solicitada. A rota opcional de navegador para álbuns depende de instalação e permissão separadas. Confira álbuns maiores que dez e links compartilhados. Grupos devem manter ordem e legenda no primeiro item.
- TikTok: foto com áudio original gera vídeo; foto sem áudio não deve ganhar uma faixa inventada. Verifique também X, YouTube, Pinterest e SoundCloud com links de teste autorizados.
- Kwai: o destino de cada redirecionamento é verificado antes do acesso. Um vídeo recomendado ou sem vínculo com o post não serve de substituto.
- Telegram: remover a mensagem original não deve impedir a entrega. Respostas preservam o tópico e só repetem o envio quando a API confirma que a mensagem de origem não existe. Não repetir após timeout ou erro ambíguo.

## Antes de atualizar a main

1. Confira o diff e os resultados de testes contra o mesmo commit da main, com as mesmas versões das dependências. Esta revisão não torna a suíte legada toda verde; se houver falha exclusiva da branch, investigue antes de avançar.
2. Faça o teste de inicialização e envio em um ambiente separado, com um bot e banco de testes. Use arquivos de configuração privados e perfis separados, se necessários. Não registre um webhook com o token de produção no ambiente de teste.
3. Abra a comparação para revisão. Publicar na `main` aciona o workflow Docker; aprove a mudança de referência e o deploy na VPS como passos separados. Confirme qual serviço, commit e imagem (em particular o digest) estão rodando antes de qualquer deploy.
4. Não substitua a pasta atual da VPS diretamente pela branch. O checkout em produção contém alterações locais e arquivos fora do Git. Preserve a revisão atualmente executada, a unidade do serviço, a configuração e os dados necessários em backup privado antes de aprovar qualquer mudança no servidor.

## Se precisar voltar

- Se só o GitHub mudou, reverta o merge com outro PR; não reescreva o histórico. O revert publica outra imagem. Não conte com a tag `latest` para voltar à revisão anterior.
- Se a VPS mudou, restaure o código/serviço ou o digest anotado antes do deploy. Valide a configuração local, a saúde do serviço, um único webhook e entregas de teste. Se houver mudanças de banco, confirme antes que a versão anterior é compatível.
