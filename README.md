
Lê ofertas de um canal, troca o código de desconto e o link pelo teu, copia a imagem e publica no teu canal. Corre num contentor Docker no teu VPS.

## Dois modos (`MODE` no `.env`)

| | **web** (por omissão) | **account** |
|---|---|---|
| Precisa de login de conta | **Não** | Sim (`botctl login`, com número de telemóvel) |
| Origem | Canais **públicos** (lê `t.me/s/canal`) | Grupos e canais, mesmo privados |
| Quem publica | O bot (tem de ser admin do teu canal) | A tua conta |
| Emojis premium | Não | Sim (se a conta tiver Premium) |
| Visível na origem | Invisível (não entra no canal) | Aparece como subscritor/membro |
| Atraso | ~2 minutos | Imediato |

## Instalar

```bash
git clone https://github.com/troberto2001/ofertas-bot.git && cd ofertas-bot && bash install.sh
```

O instalador instala o Docker (se faltar), pede as credenciais e arranca o bot. Precisas de:

1. **API_ID e API_HASH**: https://my.telegram.org → *API development tools*.
2. **BOT_TOKEN**: no Telegram, fala com o **@BotFather** → `/newbot`.
3. **OWNER_ID**: o teu ID numérico (fala com o **@userinfobot**). O bot só responde a ti.

## Configurar (modo web) — no Telegram

1. Adiciona o teu bot como **administrador do teu canal** (com permissão de publicar).
2. Abre o bot, `/start`.
3. `/adicionar t.me/nomedocanal` — canal público de origem.
4. `/destino @teucanal` — o teu canal (privado: `/destino` e reencaminha-lhe uma mensagem do canal).
5. `/linkmodelo LINK` — um link de um produto gerado na tua conta de afiliado.
6. `/codigo MEUCODIGO` — o teu código.
7. Começa em **manual** (aprovas cada oferta). Quando confiares: `/auto`.

Só publica ofertas **novas** a partir do momento em que adicionas o canal.

### Forçar / ver exemplos (as 5 últimas)

No chat do bot, o botão **🔄 Forçar: mostrar as 5 últimas** (aparece no `/start` e no `/estado`) ou o comando `/exemplo` (`/exemplo 10` para mais, máximo 10) vai buscar as ofertas mais recentes da origem, **mesmo as que já tinham passado** (ignora o "só novas" e o anti-duplicados), converte os links e envia cada uma ao teu chat com **Publicar / Rejeitar**. Nada é publicado sozinho, mesmo em `/auto`. As já publicadas nas últimas 24h vêm marcadas. No fim recebes um resumo, com o motivo das que não foi possível converter.

**Teste sem link:** o botão **🧪 Forçar sem link (teste)** ou `/teste` faz o mesmo, mas **não converte o link** (a linha do link é omitida). Serve para validar o formato, a imagem e as permissões do canal de destino sem teres o `/linkmodelo` feito. Se carregares em *Publicar*, a oferta vai para o canal tal como está; estes testes não ficam no histórico (`/ultimas`) nem contam para o limite por hora.

Outros comandos: `/estado` `/ultimas` `/pausar` `/retomar` `/limite N` `/fontes` `/remover` `/modelo` `/recarregar`.

### Como converte o link

1. Segue o link da mensagem (incluindo encurtadores como onlyaff.app) até chegar à loja.
2. Extrai o ID do produto.
3. Monta o **teu** link a partir do modelo que guardaste com `/linkmodelo` (só muda o ID do produto).

Se não conseguir converter (loja desconhecida, formato mudou, falta o `/linkmodelo`), **não publica nada** e avisa-te. Nunca republica o link de outro afiliado.

Lojas: vêm definidas em `data/rules.json` (a Hacoo vem de origem). Para outra loja, acrescenta uma regra com `host_re`, `id_re` (o grupo 1 é o ID) e `template`, e envia `/recarregar`.

### Títulos em português de Portugal

Os títulos vêm do canal de origem muitas vezes em espanhol. O bot traduz a palavra de produto do início (Camiseta → T-shirt, Bolso → Mala, Sudadera → Sweatshirt, Chaqueta → Casaco, Suéter → Camisola, Zapatillas → Sapatilhas…), os complementos que vêm logo a seguir (de mujer → de senhora) e frases fixas ("Muchos colores disponibles" → "Muitas cores disponíveis", "PARA NIÑOS" → "PARA CRIANÇAS", o aviso do link camuflado…). Marcas e modelos nunca são alterados. É um dicionário local (`app/title_translation.py`), sem serviços externos; para acrescentar palavras, edita `HEADS`, `MODS` ou `PHRASES`. `/traducao ligar|desligar` liga ou desliga (ligada por omissão).

### Se o Hacoo falhar (espera automática)

Se a conversão falhar (sessão expirada, login recusado, site em baixo), a oferta **não se perde nem é publicada sem o teu link**: fica em espera. No **próximo post novo** o bot autentica-se outra vez, converte e publica as que estavam em espera (primeiro as mais antigas), e avisa "✅ Hacoo recuperou". Em modo manual chegam-te para aprovar, como as outras. Depois de uma falha, os posts dos 2 minutos seguintes também esperam (não repete o login a cada post). Expiram ao fim de 6h. Comandos: `/espera` (ver), `/espera agora` (tentar já), `/espera limpar`. Palavra-passe errada ou captcha na Hacoo não se resolvem sozinhos: aí as ofertas ficam em espera até corrigires.

## Vários canais, rotas, menu e comissões

- **Menu**: `/menu` (ou `/start`) mostra o teclado fixo (Canais, Rotas, Comissões, Estado, Definições, Forçar, Ajuda) e o menu por botões.
- **Canais de destino**: `/canais` ou `/destino @canal` adiciona canais; todos usam o mesmo código/link de afiliado. Cada um pode ser ligado, desligado ou removido.
- **Rotas**: em `/rotas`, toca num canal e liga/desliga as origens de que ele recebe (ex.: canal 1 ← Y e Z; canal 2 ← só Z). Por omissão, todas as origens alimentam todos os canais. A deduplicação e o limite por hora são por canal.
- **Encher canal**: em 📺 Canais → canal → 📥 Encher canal, o bot copia as 35 últimas ofertas das origens ligadas a esse canal e publica-as (com o teu link e código). Pode repetir-se: as que já estão no canal não voltam a ser publicadas. Não gasta o limite por hora.
- **Avisos**: todos os avisos técnicos vêm desligados; ficam em `/problemas`. `/avisos ligar` reativa-os. As comissões chegam sempre.
- **Comissões**: a cada 30 min (:00 e :30, hora de Lisboa) o bot lê https://affiliate.hacoo.app/en-GB/conversion/reports e envia o total desse período, só se houver comissão nova. À meia-noite envia o total do dia. A 1.ª leitura é só ponto de partida (não reporta histórico). `/comissoes diagnostico` mostra o que a página devolveu, se algo não bater certo. Valores em USD; encomendas canceladas (estado *canceled*) não contam.

## Modo account

Define `MODE=account` no `.env`, corre `botctl login` e, no pedido, escreve o **número de telemóvel** (nunca o token do BotFather: um bot não lê grupos). Depois usa `/escolher` e `/destino` (botões). Emojis premium: `/modelo` e envia a mensagem com os emojis.

## Hacoo: autenticação automática (opcional)

Por omissão a sessão da Hacoo faz-se uma vez com `/hacoo_login` (em privado) e fica guardada **cifrada** (`HACOO_SESSION_KEY`), sem guardar a palavra-passe. Quando expira, o bot avisa e é preciso repetir o `/hacoo_login`.

Para o bot se autenticar **sozinho**, acrescenta ao `.env` **do servidor** (`nano /opt/ofertas-bot/.env`, nunca ao GitHub):

```
HACOO_EMAIL=o_teu_email
HACOO_PASSWORD='a_tua_palavra_passe'
```

Depois `cd /opt/ofertas-bot && docker compose up -d --force-recreate`. Compromisso: a palavra-passe fica em texto no `.env` (ficheiro só legível pelo root). Se a Hacoo pedir verificação adicional (captcha ou código), não é possível automatizar: conclui-a no site.

Quando uma conversão falha, o bot repete uma vez com um browser novo e, se a sessão tiver expirado, autentica-se e repete. Se falhar mesmo assim, avisa **no máximo uma vez a cada 30 minutos** e indica a fase em que falhou. O log (`botctl logs`) regista só a fase e o tipo de erro, nunca dados da conta.

### Verificar se a Hacoo está ligada e a converter

O botão **🔎 Verificar Hacoo** (no `/start` e no `/estado`) ou `/hacoo_teste` faz uma conversão **real**, sem publicar nada, e diz-te: se a sessão está válida, se teve de se autenticar sozinho, quantas repetições fez, quanto demorou, o link gerado e, se falhar, a fase em que falhou. Usa a oferta mais recente da origem; ou `/hacoo_teste https://www.hacoo.pl/p/123` para um produto à tua escolha.

## Reinício automático

- Se o processo **cair**, o Docker volta a levantá-lo de imediato (`restart: unless-stopped`), e também depois de reiniciar o servidor.
- Se ficar **preso** (processo vivo mas parado), um watchdog interno termina-o ao fim de 2 minutos e o Docker reinicia-o. Reinicia também se perder a ligação ao Telegram durante 5 minutos, ou (modo web) se deixar de conseguir ler os canais durante 15 minutos.
- Depois de um reinício inesperado, o bot avisa-te no chat: "⚠️ Reiniciei sozinho". O `botctl status` mostra `(healthy)` quando está tudo bem.

## Gestão no servidor

```
botctl status | logs | restart | update | backup | login | uninstall [--purge]
```

Atualizar o código: `cd ~/ofertas-bot && git pull && bash install.sh` (mantém o `.env` e os dados).

## Segurança

- O painel só responde ao dono (`OWNER_ID`). O contentor não expõe portas e corre sem privilégios.
- `data/` contém a base de dados e, no modo account, a sessão da conta (`user.session`), que dá acesso total à conta: não a partilhes. `botctl backup` inclui-a.
- Modo account: usar a conta pessoal como userbot não é oficialmente suportado pelo Telegram. Risco baixo com o limite de publicações por hora (`/limite`); considera uma conta separada.

## Cuidados legais

Confirma que as regras do canal de origem e do programa de afiliados permitem republicar o conteúdo, e que os artigos promovidos são legítimos (marcas a preços muito baixos podem ser contrafações).

## Limitações

- Modo web: só canais públicos com pré-visualização web; só a primeira foto de cada mensagem; sem emojis premium.
- Redirecionamentos feitos só por JavaScript complexo não são seguidos (HTTP, `meta refresh` e `location=` simples sim).
- Canais com "restringir guardar conteúdo" podem impedir a cópia da imagem no modo account.
