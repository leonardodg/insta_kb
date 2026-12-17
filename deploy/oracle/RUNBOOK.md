# RUNBOOK — insta_kb na Oracle (v1: busca · v2: worker)

Executado **só pelo Leonardo, no terminal**. Nada aqui roda sozinho: sem cron
de deploy, sem Watchtower, sem `git pull`/`docker pull` automático, sem
workflow que acesse a VPS. O GitHub Actions só testa, escaneia e publica a
imagem `ghcr.io/leonardodg/insta_kb:sha-<commit>`.

Cada passo traz: **por quê**, o **comando**, o **resultado esperado** e
**como desfazer**. Se o resultado não bater, **pare** e não siga para o
próximo passo.

> Segredos: nenhum valor secreto é colado em chat, commit, issue ou log.
> Senhas e tokens só existem no seu gerenciador de senhas e, quando
> necessário, nos arquivos `app.env`/`admin.env` (modo 600) da VPS.
> O **token do Muse nunca vai para a VPS**: lá fica só o hash SHA-256.

Legenda: 🖥️ = no Alienware (local) · ☁️ = na VPS · 🌐 = painel web.

---

## 0. Convenções desta sessão de shell

☁️ Defina as variáveis no início de cada sessão SSH. Os valores reais
**não** vão para o Git (o repositório é público); descubra cada um assim:

| Variável | O que é | Como descobrir (só leitura) |
|---|---|---|
| `IKB` | pasta do deploy | `~/insta-kb` (projetos próprios ficam no home; `~/docker-compose/` é só para stacks de terceiros) |
| `PG_CONTAINER` | container do Postgres compartilhado | `docker ps --format '{{.Names}}\t{{.Image}}' \| grep -i postgres` (o de imagem `pgvector/pgvector:...`) |
| `PG_SUPER` | superuser desse Postgres (nome, não senha) | `docker exec <container> sh -c 'echo "$POSTGRES_USER"'` |

```bash
export IKB=~/insta-kb                  # pasta do deploy na VPS
export PG_CONTAINER=<container-do-postgres-compartilhado>
export PG_SUPER=<superuser-impresso-acima>
cd "$IKB" 2>/dev/null || true
```

Comando de compose usado em todo o RUNBOOK (o `-p` fixa o nome do projeto,
evitando uma stack duplicada):

```bash
alias ikb='docker compose -p insta_kb -f "$IKB/compose.yml" --env-file "$IKB/state/current.env"'
```

O arquivo enviado no 2A.2 chama `compose.yml`; mantenha esse nome (o alias
depende dele).

**Armadilha:** variável **exportada na sessão** ganha do `--env-file`. Um
`IMAGE_TAG`/`WORKER_IMAGE_TAG` antigo no shell faz o compose subir a versão
antiga mesmo com o `state/current.env` certo (e o `--force-recreate` não
resolve). As versões vivem **só** no arquivo:

```bash
unset IMAGE_TAG WORKER_IMAGE_TAG
ikb --profile worker config | grep 'image:'      # confira a tag antes de subir
```

---

## Fase 2A — Oracle só para busca (sem porta pública)

Gate de saída: `/healthz` 200 e `/mcp` 401 **em loopback**; contagens iguais
à T0; 100% dos embeddings em `@cf/baai/bge-m3`; nenhuma porta nova em
`0.0.0.0`.

Pré-requisito externo: **imagem publicada no GHCR**. Isso só acontece depois
que você aprovar o merge da branch na `main` (o `release.yml` publica apenas
em push na `main`). Os passos 2A.1–2A.6 não dependem da imagem.

### 2A.1 Preflight (somente leitura, não altera nada)

**Por quê:** confirmar arquitetura, espaço, versões e, principalmente, se o
Postgres compartilhado tem **pgvector** e é alcançável por rede Docker. Sem
isso o restore falha no meio.

☁️

```bash
uname -m                                   # esperado: aarch64
docker version --format '{{.Server.Version}}'
docker compose version
df -h / | tail -1                          # esperado: dezenas de GB livres
nginx -v                                   # anote a versão (Fase 3)
ss -lntp | grep -E ':8849\b' || echo "porta 8849 livre"

# Descobrir o container do Postgres compartilhado e a rede dele
docker ps --format '{{.Names}}\t{{.Image}}' | grep -i postgres
docker inspect "$PG_CONTAINER" --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}'
docker inspect "$PG_CONTAINER" --format '{{range .HostConfig.PortBindings}}{{.}}{{end}}'

# Versão do servidor e do pgvector disponível
docker exec "$PG_CONTAINER" psql -U "$PG_SUPER" -d postgres -Atc "show server_version"
docker exec "$PG_CONTAINER" psql -U "$PG_SUPER" -d postgres -Atc \
  "select name, default_version from pg_available_extensions where name='vector'"
docker exec "$PG_CONTAINER" psql -U "$PG_SUPER" -d postgres -Atc \
  "select 1 from pg_database where datname='insta_kb'" | grep -q 1 && echo "JÁ EXISTE insta_kb" || echo "insta_kb livre"
```

🖥️ **No seu PC, não na VPS:** compare com a origem (Postgres local do insta_kb):

```bash
# usuário e banco vêm do env do container (nenhuma senha aparece)
docker exec insta_kb_devcontainer-postgres-1 sh -c \
  'psql -U "${POSTGRES_USER:-kb}" -d "${POSTGRES_DB:-knowledge}" -Atc "show server_version"'
docker exec insta_kb_devcontainer-postgres-1 sh -c \
  'psql -U "${POSTGRES_USER:-kb}" -d "${POSTGRES_DB:-knowledge}" -Atc "select extversion from pg_extension where extname = \$\$vector\$\$"'
```

**Esperado:**
- `aarch64`; a linha do `vector` aparece no Postgres compartilhado;
- versão major do servidor da VPS **≥** a da origem; versão do pgvector da VPS **≥** a da origem;
- `insta_kb livre`; porta 8849 livre;
- o Postgres compartilhado está numa rede Docker nomeada (anote o nome:
  será o `PG_NETWORK`). Se o único acesso for porta publicada no host,
  **pare** e me chame: o compose precisa de outro desenho.

**PARE se:** não houver `vector` disponível, ou a versão da VPS for menor
que a da origem.

**Desfazer:** nada a desfazer (só leitura).

☁️ Teste de alcance pela rede Docker (usa a própria imagem do Postgres, sem
baixar nada):

```bash
export PG_NETWORK=<rede-anotada-acima>
docker run --rm --network "$PG_NETWORK" --entrypoint pg_isready \
  "$(docker inspect -f '{{.Config.Image}}' "$PG_CONTAINER")" -h "$PG_CONTAINER" -p 5432
```

**Esperado:** `...:5432 - accepting connections`. **Desfazer:** nada (`--rm`).

### 2A.2 Pasta do deploy e arquivos versionados

**Por quê:** a VPS recebe só os modelos revisados no Git (compose, SQL,
Nginx), copiados por você a partir do commit que você revisou. Não há `git
pull` na VPS.

🖥️ (na raiz do repositório, no commit revisado):

```bash
git rev-parse --short HEAD        # anote: é a versão dos modelos enviados
scp -r deploy/oracle <usuario>@<vps>:/tmp/insta-kb-deploy
```

☁️

```bash
install -d -m 750 "$IKB" "$IKB/state"   # no seu home: sem sudo
cp -r /tmp/insta-kb-deploy/. "$IKB/" && rm -rf /tmp/insta-kb-deploy
ls "$IKB"                          # compose.yml RUNBOOK.md app.env.example ... nginx/ sql/
```

**Esperado:** os arquivos em `$IKB`, pasta com modo 750.
**Desfazer:** `rm -rf "$IKB"` (ainda não há dados nem containers).

### 2A.3 Roles e database no Postgres compartilhado

**Por quê:** isolamento dentro do Postgres que outros projetos usam. Duas
roles sem superuser, com limite de conexões e `statement_timeout`:
`insta_kb` (dona, só para re-embedding) e `insta_kb_ro` (**somente
leitura**, usada pelo MCP público). Mesmo com o token do Muse vazado, não dá
para escrever no banco.

☁️

```bash
docker exec -i "$PG_CONTAINER" psql -U "$PG_SUPER" -d postgres -v ON_ERROR_STOP=1 \
  < "$IKB/sql/01_roles.sql"
```

Senhas: gere **duas** com `openssl rand -hex 32` (só `0-9a-f`, nada a
escapar na URL) e guarde no gerenciador de senhas. Defina-as pelo prompt do
`\password` (não ecoa; o psql envia só o hash SCRAM).

**Não cole este passo como bloco.** Primeiro abra o psql (só esta linha):

```bash
docker exec -it "$PG_CONTAINER" psql -U "$PG_SUPER" -d postgres
```

Com o prompt `postgres=#` na tela, digite **uma linha por vez** e espere o
psql pedir a senha (`Enter new password for user "insta_kb":` e depois
`Enter it again:`) antes da próxima:

```text
\password insta_kb
\password insta_kb_ro
\q
```

Confira (mostra só se a senha existe, nunca o valor):

```bash
docker exec "$PG_CONTAINER" psql -U "$PG_SUPER" -d postgres -Atc \
  "select rolname, rolpassword is not null from pg_authid where rolname like 'insta_kb%' order by 1"
# esperado: insta_kb|t  e  insta_kb_ro|t
```

**Esperado:** `CREATE ROLE` ×2, `ALTER ROLE` ×3, `CREATE DATABASE`,
`REVOKE`, `GRANT`, `CREATE EXTENSION`, sem `ERROR`.
**Desfazer:** `docker exec -i "$PG_CONTAINER" psql -U "$PG_SUPER" -d postgres -v ON_ERROR_STOP=1 < "$IKB/sql/99_rollback.sql"` (apaga só `insta_kb` e as duas roles).

### 2A.4 Enviar o dump da T0 e conferir integridade

**Por quê:** o dump verificado na T0 (restore testado, SHA-256 anotado) é a
fonte. O SHA-256 garante que o arquivo chegou inteiro.

🖥️

```bash
scp <caminho-do-dump-da-T0> <usuario>@<vps>:/tmp/insta_kb.dump
```

☁️

```bash
sha256sum /tmp/insta_kb.dump
# esperado: 023cdf1f0807c199796c06a75640ef9c16e3cd96fca99135698023ea7580951d
chmod 600 /tmp/insta_kb.dump
```

**Esperado:** hash idêntico ao anotado na T0. **Desfazer:** `rm /tmp/insta_kb.dump`.

### 2A.5 Restore, permissões de leitura e contagens

**Por quê:** `--no-owner --role=insta_kb` faz todos os objetos pertencerem à
role dona (e não ao usuário da origem); `--no-privileges` descarta GRANTs da
máquina local; `--no-comments` evita erro no `COMMENT ON EXTENSION`, que
exige superuser.

☁️

```bash
docker exec -i "$PG_CONTAINER" pg_restore -U "$PG_SUPER" -d insta_kb \
  --no-owner --no-privileges --no-comments --role=insta_kb --exit-on-error \
  < /tmp/insta_kb.dump && echo "RESTORE OK"

docker exec -i "$PG_CONTAINER" psql -U "$PG_SUPER" -d insta_kb -v ON_ERROR_STOP=1 \
  < "$IKB/sql/02_grants.sql"

docker exec -i "$PG_CONTAINER" psql -U "$PG_SUPER" -d insta_kb -At \
  < "$IKB/sql/10_checks.sql"
```

**Esperado:**
- `RESTORE OK`;
- contagens `3998|16207|16207`; `10145608` caracteres;
- modelos `fake-embed-test-v2|1271` e `mxbai-embed-large|14936` (ainda antigos: o re-embedding vem no 2A.10);
- alembic `86ae1c999810`.

**Desfazer:** rodar `99_rollback.sql` e refazer a partir do 2A.3.
Depois de conferido: `rm /tmp/insta_kb.dump` (o original segue no Alienware e no HD).

### 2A.6 Segredos do app: `app.env` e `admin.env`

**Por quê:** a imagem não tem nenhum segredo; eles entram como variáveis de
ambiente lidas de arquivos com modo 600 que só existem na VPS.

**Token do Muse** 🖥️ (no Alienware). O token nasce numa variável e nunca
passa por um prompt invisível (colar ali falha sem aviso e gera o hash de
outra coisa):

```bash
T=$(openssl rand -hex 32)
printf '%s' "$T" | wl-copy                        # cole no gerenciador de senhas (Muse usa na Fase 4)
printf '%s' "$T" | sha256sum | cut -d' ' -f1      # HASH: é ele que vai para o app.env
wl-copy --clear; unset T
```

Conferência na VPS depois de subir o MCP:
`docker exec insta-kb-mcp printenv MCP_AUTH_TOKEN_SHA256 | cut -c1-8` = início do hash.

**Token de produção do Workers AI** 🌐 (Cloudflare → *My Profile → API
Tokens → Create Token*, template **Workers AI**):
- escopo: só esta conta;
- *Client IP Address Filtering*: o IP público da VPS (o token só funciona de lá);
- TTL: defina uma data de expiração e anote para rotação.

O token é copiado **direto para o editor na VPS**, nunca para o chat.

☁️

```bash
cd "$IKB"
install -m 600 app.env.example app.env
install -m 600 admin.env.example admin.env
nano app.env      # DATABASE_URL (role insta_kb_ro, host = $PG_CONTAINER), hash do token do Muse, Workers AI
nano admin.env    # DATABASE_URL da role insta_kb (dona)
ls -l app.env admin.env           # esperado: -rw-------
grep -c '<' app.env admin.env     # esperado: 0 e 0 (nenhum placeholder sobrando)
```

`DATABASE_URL` deve ser a URL **completa**. Variáveis `POSTGRES_*` soltas
não têm efeito.

**Desfazer:** `shred -u app.env admin.env` e revogar o token do Workers AI no painel.

### 2A.7 Fixar a versão da imagem e baixar

**Por quê:** a VPS sempre roda uma tag **imutável** `sha-<commit>` anotada em
`state/current.env`. Trocar de versão (ou voltar) é editar esse arquivo.

Pré-requisito 🌐: depois do primeiro publish, em GitHub → *Packages →
insta_kb → Package settings*, mude a visibilidade para **Public** (uma vez),
para a VPS puxar sem token. O repositório já é público, e a imagem não tem
segredos (o Trivy confere isso no CI).

Pegue a tag e o digest no *Summary* do workflow **Release image** da `main`.

☁️

```bash
cd "$IKB"
cat > state/current.env <<EOF
IMAGE_TAG=sha-<commit-completo-do-summary>
PG_NETWORK=$PG_NETWORK
EOF
chmod 640 state/current.env
ikb config --quiet && echo "COMPOSE OK"
ikb pull mcp
docker image inspect "ghcr.io/leonardodg/insta_kb:$(sed -n 's/^IMAGE_TAG=//p' state/current.env)" \
  --format '{{index .RepoDigests 0}} {{.Architecture}}'
```

**Esperado:** `COMPOSE OK`; digest igual ao do *Summary*; arquitetura `arm64`.
**Desfazer:** `docker image rm <imagem>`.

### 2A.8 Smoke real do Workers AI (bge-m3)

**Por quê:** é o primeiro uso do token de produção. Prova conta, token, modelo
e formato da resposta antes de gastar quota com o re-embedding.

☁️

```bash
ikb --profile admin run --rm admin python -m app embed-smoke
```

**Esperado:** `OK model=@cf/baai/bge-m3 vetores=2 dim=1024 latencia_ms=...`.
Códigos de saída: `2` = configuração faltando (o nome da variável é
mostrado); `3` = token recusado (permissão, filtro de IP ou expirado);
`4` = erro da API. O token nunca é impresso.

**Desfazer:** nada (só leitura na Cloudflare).

☁️ Conferir as migrations com a imagem:

```bash
ikb --profile admin run --rm admin alembic current
```

**Esperado:** `86ae1c999810 (head)`.

### 2A.9 Subir o MCP público em loopback

**Por quê:** subir antes do Nginx valida auth e busca sem nada exposto à
internet.

☁️

```bash
ikb up -d mcp
sleep 20; docker inspect -f '{{.State.Health.Status}}' insta-kb-mcp   # esperado: healthy
curl -s -w ' %{http_code}\n' http://127.0.0.1:8849/healthz          # {"status":"ok"} 200
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8849/mcp \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}'
# esperado: 401
ss -lnt | grep 8849                # esperado: SÓ 127.0.0.1:8849
docker logs insta-kb-mcp 2>&1 | tail -20   # sem Traceback
```

Checagem completa com o token: rode o bloco da seção
[Checagem autenticada](#checagem-autenticada-curl) com
`MCP_URL=http://127.0.0.1:8849/mcp`.

**Esperado:** `sessão: ok`, exatamente `kb_list_documents` e
`knowledge_search`, `"ok":true`. Antes do re-embedding,
`mode=hybrid` vem com resultados só de palavra-chave, porque ainda não há
vetores bge-m3. É normal.

**Desfazer:** `ikb down` (para e remove o container; o banco não é tocado).

### 2A.10 Re-embedding com bge-m3

**Por quê:** os vetores atuais são do `mxbai-embed-large` (e 1.271 têm o
rótulo errado `fake-embed-test-v2`). Os dois modelos têm 1024 dimensões, e
misturá-los estragaria a busca. O comando grava um lote por vez, então pode
ser interrompido e retomado.

Custo estimado: cerca de 3,6 mil neurons, dentro da quota gratuita diária
(10 mil).

☁️

```bash
# 1) simulação: não grava nada; mostra pendências e custo estimado
ikb --profile admin run --rm admin python -m app reembed

# 2) dois lotes de verdade, para conferir
ikb --profile admin run --rm admin python -m app reembed --apply --max-batches 2
docker exec -i "$PG_CONTAINER" psql -U "$PG_SUPER" -d insta_kb -At \
  -c "select model, count(*) from embeddings group by model order by model"

# 3) o resto (pode interromper com Ctrl+C e rodar de novo: retoma)
ikb --profile admin run --rm admin python -m app reembed --apply
docker exec -i "$PG_CONTAINER" psql -U "$PG_SUPER" -d insta_kb -At < "$IKB/sql/10_checks.sql"
```

**Esperado:** no passo 2, `@cf/baai/bge-m3|100` aparece. No final,
`@cf/baai/bge-m3|16207` é o **único** modelo e as contagens seguem
`3998|16207|16207`. Saída `3` significa token recusado; `4`, erro da API:
rode de novo mais tarde, que ele retoma.

**Desfazer:** os vetores antigos são substituídos. Para voltar, rode o
restore do 2A.5 de novo a partir do dump (2A.3 → 2A.5).

Depois, rode outra vez a [Checagem autenticada](#checagem-autenticada-curl).
Agora a busca semântica funciona de fato.

**Gate 2A:** loopback 200/401; contagens batem; 100% bge-m3; `ss -lnt` sem
nada novo em `0.0.0.0`.

---

## Fase 3 — Nginx + Certbot (HTTPS público)

Gate de saída: HTTPS válido; 401 sem token; 404 fora de `/mcp` e `/healthz`;
429 em abuso.

Desenho: igual aos outros sites da VPS. O DNS fica **com proxy da
Cloudflare** (nuvem laranja) e a porta 443 da VPS só aceita as faixas da
Cloudflare. O vhost lê o IP real do cliente no `CF-Connecting-IP` (bloco
`set_real_ip_from` da etapa 2), então o limite por IP continua valendo por
cliente. Os vhosts seguem o padrão `sites-available/` + link em
`sites-enabled/`.

> **Atualização:** o Bot Fight Mode da Cloudflare bloqueia o Muse (403) e
> não aceita exceção no plano Free. Depois da 3.5, siga a **Fase 3B**: só o
> insta-kb sai do proxy (DNS only) e é atendido direto na 443; os outros
> sites continuam só via Cloudflare.

### 3.1 DNS e Cloudflare

🌐 No DNS de `leodg.dev` (Cloudflare), crie um registro `A` para `insta-kb`
com o IP público da VPS (☁️ `curl -4 -s https://ifconfig.me`), **proxy
ligado** (nuvem laranja). Em *SSL/TLS → Overview*, o modo do domínio deve
ser **Full (strict)**.

🖥️ `dig +short insta-kb.leodg.dev @1.1.1.1` → IPs da Cloudflare
(`104.x`/`172.x`), não o da VPS. Se aparecer `185.199.108–111.153`, o
registro está apontando para o GitHub Pages: corrija o IP.
**Desfazer:** apagar o registro.

### 3.2 Etapa 1: só porta 80, para o desafio ACME

**Por quê:** o bloco 443 aponta para um certificado que ainda não existe. Se
ele entrar agora, o `nginx -t` falha e o reload derruba **todos** os sites.

☁️ Confira antes que `sites-enabled/` só tem links para **arquivos** (um
link para uma pasta quebra o `nginx -t`):

```bash
grep -n include /etc/nginx/nginx.conf        # conf.d/*.conf e sites-enabled/*
ls -l /etc/nginx/sites-enabled/              # nenhum "-> /etc/nginx/sites-available/" (pasta)
sudo nginx -t                                # tem de passar ANTES de mexer
```

```bash
sudo install -d -m 755 /var/www/certbot
sudo cp "$IKB/nginx/insta-kb-limits.conf"     /etc/nginx/sites-available/insta-kb-limits.conf
sudo cp "$IKB/nginx/insta-kb.stage1-http.conf" /etc/nginx/sites-available/insta-kb.conf
sudo ln -s /etc/nginx/sites-available/insta-kb-limits.conf /etc/nginx/sites-enabled/insta-kb-limits.conf
sudo ln -s /etc/nginx/sites-available/insta-kb.conf        /etc/nginx/sites-enabled/insta-kb.conf
sudo nginx -t && sudo systemctl reload nginx
curl -s -o /dev/null -w '%{http_code}\n' http://insta-kb.leodg.dev/   # esperado: 404
```

**Esperado:** `syntax is ok`, `test is successful`, `404`.
**Desfazer:** `sudo rm /etc/nginx/sites-enabled/insta-kb.conf /etc/nginx/sites-enabled/insta-kb-limits.conf && sudo nginx -t && sudo systemctl reload nginx`
(use `rm` só no **link**; nunca `rm -r` nem barra no fim).

### 3.3 Certificado

**Por quê:** o modo `--webroot` não mexe na configuração do Nginx (o
`certbot --nginx` reescreveria o vhost e brigaria com a etapa 2). A
renovação usa o timer do próprio Certbot; isso não é deploy automático.

☁️ Primeiro o ensaio (não conta no limite de 5 falhas/hora do Let's Encrypt):

```bash
certbot --version
sudo certbot certonly --webroot -w /var/www/certbot -d insta-kb.leodg.dev --dry-run
sudo certbot certonly --webroot -w /var/www/certbot -d insta-kb.leodg.dev \
  --deploy-hook "systemctl reload nginx"
sudo certbot renew --dry-run --cert-name insta-kb.leodg.dev
```

**Esperado:** `The dry run was successful`; `Successfully received
certificate`; renovação em ensaio sem falhas.
**Desfazer:** `sudo certbot delete --cert-name insta-kb.leodg.dev`.

### 3.4 Etapa 2: HTTPS e proxy para o MCP

**Por quê:** abre só `/mcp` e `/healthz`. Todo o resto responde 404. Os
limites por IP ficam dentro dos `location`, sem afetar outros sites. O
arquivo já usa `listen 443 ssl http2;`, que funciona no nginx 1.24.

```bash
sudo cp "$IKB/nginx/insta-kb.stage2-https.conf" /etc/nginx/sites-available/insta-kb.conf
sudo nginx -t && sudo systemctl reload nginx
```

O link em `sites-enabled/` é o mesmo da etapa 1. **Não** copie para
`conf.d/`: dois arquivos com o mesmo `server_name` geram `conflicting
server name` e só um deles vale.

**Desfazer:** voltar para a etapa 1:
`sudo cp "$IKB/nginx/insta-kb.stage1-http.conf" /etc/nginx/sites-available/insta-kb.conf && sudo nginx -t && sudo systemctl reload nginx`.

### 3.5 Testes de fora

🖥️ Num terminal **novo** (se um comando não imprimir nada, nem `000`, o
terminal está com a saída quebrada; `echo teste` confirma):

```bash
U=https://insta-kb.leodg.dev
curl -s -w ' %{http_code}\n' $U/healthz                         # {"status":"ok"} 200
curl -sI $U/healthz | grep -i '^server'                         # server: cloudflare
curl -s -o /dev/null -w '%{http_code}\n' $U/                    # 404
curl -s -o /dev/null -w '%{http_code}\n' $U/docs                # 404
curl -s -o /dev/null -w '%{http_code}\n' -X POST $U/mcp \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}'
# esperado: 401
curl -sI http://insta-kb.leodg.dev/healthz | head -1            # 301
# abuso: 40 requisições rápidas no /healthz (burst 5) -> a partir da ~7ª vem 429,
# com um 200 a cada ~1 s (taxa de 60/min). No /mcp o burst é 20.
for i in $(seq 1 40); do curl -s -o /dev/null -w '%{http_code} ' $U/healthz; done; echo
```

☁️ Confirme que o Nginx vê o **seu** IP, não o da Cloudflare:

```bash
sudo tail -3 /var/log/nginx/insta-kb.access.log | cut -d' ' -f1   # seu IP de casa, não 104.x/172.x/162.158.x
```

Depois, a [Checagem autenticada](#checagem-autenticada-curl) com
`MCP_URL=https://insta-kb.leodg.dev/mcp`: `sessão: ok`, as 2 tools e
`"ok":true`.

☁️ Confirme que o token não aparece em log nenhum:

```bash
sudo grep -c -i 'authorization\|bearer' /var/log/nginx/insta-kb.access.log   # 0
docker logs insta-kb-mcp 2>&1 | grep -ci 'bearer'                            # 0
```

**Gate 3:** todos os itens acima conferem.

---

## Fase 3B — insta-kb direto na 443, fora do proxy da Cloudflare

**Por quê:** com a nuvem laranja, o **Bot Fight Mode** da Cloudflare (plano
Free) responde 403 ao Muse antes de a chamada chegar à VPS. Ele não pode
ser pulado por regra de WAF (roda fora do Ruleset Engine), e desligá-lo
afetaria todos os sites de `leodg.dev`. O MCP continua na porta padrão
**443**: só o registro `insta-kb` vira **DNS only** (nuvem cinza) e passa
a ser atendido direto pela VPS.

**O ponto delicado:** hoje quem garante que os outros sites só recebem
tráfego da Cloudflare é o **ufw** (443 liberada só para as faixas dela). O
ufw filtra por IP e porta, não pelo nome do site; para o insta-kb atender
clientes diretos, a 443 precisa abrir para todos. Então essa garantia muda
de lugar e passa para **dentro do Nginx**: cada bloco 443 dos outros sites
inclui `snippets/somente-cloudflare.conf`, que fecha (código 444, sem
resposta) qualquer conexão que não venha da Cloudflare, da VPN ou das redes
Docker. A lista é a mesma do ufw. O teste usa `$realip_remote_addr` (o IP
da conexão), então um header `CF-Connecting-IP`/`X-Forwarded-For` falso não
fura o bloqueio, mesmo em site que usa `set_real_ip_from`.

**Ordem pensada para não abrir nada antes da hora:** (1) inventário, (2)
backup do Nginx, (3) proteção dos outros sites no Nginx (sem efeito ainda,
porque o ufw continua fechado), (4) vhost do insta-kb na etapa 3, (5) ufw,
(6) teste direto no IP, (7) DNS cinza, (8) testes.

### Compensações de segurança (por que a exposição direta é aceitável)

| Risco da exposição direta | Compensação |
|---|---|
| Sem WAF/anti-bot da Cloudflare na frente do MCP | O MCP é **somente leitura**, com 2 tools, e só responde com **Bearer**. A VPS guarda só o SHA-256 do token (256 bits aleatórios; comparação em tempo constante). Força bruta é inviável. |
| Abuso e volume | Limite **por IP** no Nginx (60/min, burst 20 no `/mcp` e 5 no `/healthz`; 10 conexões simultâneas), limite **por token** na aplicação (`MCP_PUBLIC_RATE_PER_MIN`), corpo de no máximo 64 KB e timeouts curtos. Sem a Cloudflare, o IP no log e no limite é o **real** do cliente. |
| Clientes insistentes (scanner, token errado em loop) | **fail2ban** (opcional, 3B.10): 20 respostas 401/429 em 10 min dão ban de 1 h, **só na 443**. É um complemento: o limite do Nginx já segura a taxa, e o ban só tira o cliente da fila. |
| **IP de origem da VPS fica público** (o DNS cinza mostra o IP) | Nos outros sites nada muda para quem passa pela Cloudflare, e uma conexão direta neles recebe 444 (o `somente-cloudflare.conf` reproduz no Nginx a regra que estava no ufw). A porta 80 já era aberta para todos antes desta fase (o ufw libera a 80), então ela não piora. SSH, Postgres (`127.0.0.1:5434`) e MCP (`127.0.0.1:8849`) continuam fora da internet. Ataque volumétrico direto ao IP perde a proteção da Cloudflare: aceito para um serviço pessoal; se acontecer, o rollback (3B.11) devolve tudo para trás da Cloudflare em minutos. |
| Token em log | O `access_log` usa o formato `combined`, que **não** grava o header `Authorization`; a aplicação também não loga o token. Conferência no 3B.8 (`grep -c` = 0). |
| Certificado | O Let's Encrypt atual continua valendo (o certificado não depende do proxy). A renovação usa o desafio HTTP na porta 80, que agora chega direto à VPS; ensaio no 3B.9. TLS 1.2/1.3 e HSTS no vhost. Expiração vigiada pelo Uptime Kuma (5A). |
| Esquecer o snippet num site novo | Regra: **todo vhost novo na 443, exceto o insta-kb, inclui `somente-cloudflare.conf`**. A conferência do 3B.3 (lista de vhosts 443 sem o snippet) vale rodar sempre que um site for criado. |

### 3B.1 Inventário (só leitura)

☁️

```bash
sudo nginx -t                                                  # tem de passar ANTES de qualquer mudança
ls /etc/nginx/snippets/ 2>/dev/null || echo "sem pasta snippets"
ls -l /etc/nginx/sites-enabled/ /etc/nginx/conf.d/             # o que está ATIVO (links e arquivos)
# vhosts ATIVOS com bloco 443 (recebem o snippet; o insta-kb NÃO). Só os
# ativos: backups (.bak, -old) em sites-available ficam intocados.
for f in /etc/nginx/sites-enabled/* /etc/nginx/conf.d/*.conf; do [ -e "$f" ] && readlink -f "$f"; done \
  | sort -u | xargs -r sudo grep -l -E 'listen\s+(([0-9.]+|\[::\]):)?443\b' | grep -v -E 'insta-kb|origem-cloudflare'
# algum já usa geo/allow/deny/real_ip? (só para saber; o snippet convive com eles)
sudo grep -n -E 'geo |allow |deny |set_real_ip_from|real_ip_header' /etc/nginx/sites-available/* /etc/nginx/conf.d/* | grep -v insta-kb
sudo nginx -T 2>/dev/null | grep -n -E 'listen .*443.*default_server'   # padrão da 443 ATIVO (vazio = o 1º bloco 443 carregado)
sudo ufw status numbered | grep -E '\b(80|443)\b'
which fail2ban-client && sudo fail2ban-client version || echo "fail2ban não instalado"
```

**Esperado:** `test is successful` e a lista de vhosts 443 **ativos**
(caminhos reais, já resolvidos dos links). Anote quantos são (N): o 3B.3
confere que todos receberam o snippet. Se o ufw tiver faixas na 443 que não
estão em `origem-cloudflare.conf`, acrescente-as lá antes do 3B.3.
**PARE se:** o `nginx -t` falhar (corrija antes; nada aqui pode piorar um
Nginx que já está quebrado).
**Desfazer:** nada (só leitura).

### 3B.2 Backup do Nginx

**Por quê:** o 3B.3 edita os vhosts dos outros sites. Com o backup, o
rollback é um comando.

☁️

```bash
sudo tar -C /etc -czf "$IKB/state/nginx-antes-3b.tgz" nginx
sudo tar -tzf "$IKB/state/nginx-antes-3b.tgz" | head -3        # nginx/ ...
```

**Desfazer:** nada (só cria o arquivo).

### 3B.3 Proteção dos outros sites dentro do Nginx

**Por quê:** reproduz no Nginx a regra "só Cloudflare" do ufw, site a
site, **antes** de abrir a 443. Enquanto o ufw estiver fechado, isso não
muda nada para ninguém (só a Cloudflare chega na 443 hoje).

🖥️ Envie os arquivos (do commit revisado):

```bash
scp deploy/oracle/nginx/origem-cloudflare.conf deploy/oracle/nginx/snippets/somente-cloudflare.conf \
  deploy/oracle/nginx/insta-kb.stage3-direto.conf ubuntu@<host-da-vps>:/tmp/
```

☁️ A variável (contexto `http`) e o snippet:

```bash
cp /tmp/origem-cloudflare.conf /tmp/somente-cloudflare.conf /tmp/insta-kb.stage3-direto.conf "$IKB/nginx/"
sudo cp /tmp/origem-cloudflare.conf /etc/nginx/sites-available/origem-cloudflare.conf
sudo ln -s /etc/nginx/sites-available/origem-cloudflare.conf /etc/nginx/sites-enabled/origem-cloudflare.conf
sudo install -d -m 755 /etc/nginx/snippets
sudo cp /tmp/somente-cloudflare.conf /etc/nginx/snippets/somente-cloudflare.conf
sudo nginx -t                                                  # ainda sem uso: só define a variável
```

☁️ Inclua o snippet nos blocos 443 dos **outros** sites. O `sed` insere a
linha logo depois de cada `listen ... 443` **IPv4** (um por bloco), só nos
arquivos **ativos** (links de `sites-enabled/` resolvidos para o arquivo
real, mais `conf.d/`), **exceto** os do insta-kb. O `readlink -f` importa:
`sed -i` num link trocaria o link por uma cópia.

```bash
ALVOS=$(for f in /etc/nginx/sites-enabled/* /etc/nginx/conf.d/*.conf; do [ -e "$f" ] && readlink -f "$f"; done \
  | sort -u | xargs -r sudo grep -l -E 'listen\s+(([0-9.]+|\[::\]):)?443\b' | grep -v -E 'insta-kb|origem-cloudflare')
echo "$ALVOS"                                                  # a mesma lista (N) do 3B.1
for f in $ALVOS; do
  sudo grep -q 'somente-cloudflare.conf' "$f" && { echo "já tem: $f"; continue; }
  sudo sed -i -E '/^\s*listen\s+([0-9.]+:)?443\b/a\    include /etc/nginx/snippets/somente-cloudflare.conf;' "$f"
  echo "ok: $f"
done
```

Confira (todo bloco 443 tem de ter o snippet):

```bash
for f in $ALVOS; do
  printf '%-60s blocos443=%s snippet=%s\n' "$f" \
    "$(sudo grep -c -E '^\s*listen\s+([0-9.]+:)?443\b' "$f")" "$(sudo grep -c somente-cloudflare.conf "$f")"
done
sudo nginx -t && sudo systemctl reload nginx
```

**Esperado:** em cada linha, `blocos443` = `snippet` (o `listen` IPv6
`[::]:443` não conta: o snippet vale para o bloco inteiro). `test is
successful`. Os sites seguem abrindo normalmente pelo navegador (via
Cloudflare). Se algum arquivo tiver um bloco 443 só com `listen [::]:443`,
inclua a linha à mão com `sudo nano` dentro desse `server { }`.
**Desfazer:** `sudo tar -C /etc -xzf "$IKB/state/nginx-antes-3b.tgz" && sudo nginx -t && sudo systemctl reload nginx`.

### 3B.4 Vhost do insta-kb: etapa 3 (direto)

**Por quê:** mesmo vhost da etapa 2, sem o bloco `real_ip` (sem
Cloudflare, o IP da conexão já é o real) e **sem** o snippet. Porta 80 só
para o Certbot e redirecionamento.

☁️

```bash
sudo cp /tmp/insta-kb.stage3-direto.conf /etc/nginx/sites-available/insta-kb.conf
rm -f /tmp/origem-cloudflare.conf /tmp/somente-cloudflare.conf /tmp/insta-kb.stage3-direto.conf
sudo grep -c -E '^\s*(set_real_ip_from|include .*somente-cloudflare)' /etc/nginx/sites-available/insta-kb.conf   # 0
sudo nginx -t && sudo systemctl reload nginx
curl -s -w ' %{http_code}\n' --resolve insta-kb.leodg.dev:443:127.0.0.1 https://insta-kb.leodg.dev/healthz   # 200
```

**Desfazer:** `sudo cp "$IKB/nginx/insta-kb.stage2-https.conf" /etc/nginx/sites-available/insta-kb.conf && sudo nginx -t && sudo systemctl reload nginx`.

### 3B.5 Firewall da VPS (ufw): 443 para todos

**Por quê:** só assim um cliente fora da Cloudflare chega à 443. As regras
antigas por faixa da Cloudflare ficam (inofensivas) para o rollback ser
simples.

☁️

```bash
sudo ufw allow proto tcp to any port 443 comment 'insta-kb direto (Fase 3B)'
sudo ufw status numbered | grep -E '443.*Anywhere'           # 443 ALLOW IN Anywhere (v4 e v6)
```

**Desfazer:** `sudo ufw delete allow proto tcp to any port 443`.

🌐 **Oracle:** confira a regra de entrada da 443 na Security List ou no NSG
da instância (onde estiver a regra da 80). Se a origem não for `0.0.0.0/0`,
adicione uma Ingress Rule TCP, origem `0.0.0.0/0`, destino `443`
(descrição `insta-kb direto`). O teste do 3B.6 mostra se falta.

### 3B.6 Teste direto no IP (ainda com a nuvem laranja)

🖥️ O `--resolve` pula o DNS e vai direto na VPS:

```bash
IP=<ip-da-vps>
curl -s -w ' %{http_code}\n' --resolve insta-kb.leodg.dev:443:$IP https://insta-kb.leodg.dev/healthz
# esperado: {"status":"ok"} 200
curl -s -o /dev/null -w '%{http_code}\n' --resolve <outro-site>.leodg.dev:443:$IP https://<outro-site>.leodg.dev/; echo "exit=$?"
# esperado: 000 e exit 52 ou 92 (conexão fechada pelo 444) -- NUNCA a página do site
curl -s -o /dev/null -w '%{http_code}\n' https://<outro-site>.leodg.dev/
# esperado: o código normal do site (pela Cloudflare)
```

**PARE se:** o outro site responder direto pelo IP (o snippet faltou nele:
volte ao 3B.3) ou o insta-kb der `000` por timeout (falta a regra da
Oracle ou do ufw).

### 3B.7 DNS: nuvem cinza só no insta-kb

🌐 Cloudflare → DNS → registro `A` `insta-kb` → **DNS only** (nuvem cinza),
mesmo IP. Os outros registros continuam laranja.

🖥️

```bash
dig +short insta-kb.leodg.dev @1.1.1.1      # <ip-da-vps> (não 104.x/172.x)
```

Cache local mostrando IP da Cloudflare: espere até 5 min ou `resolvectl flush-caches`.
**Desfazer:** voltar a nuvem para laranja.

### 3B.8 Testes de fora

🖥️ Num terminal novo:

```bash
U=https://insta-kb.leodg.dev
curl -s -w ' %{http_code}\n' $U/healthz                         # {"status":"ok"} 200
curl -sI $U/healthz | grep -i '^server'                         # server: nginx (não cloudflare)
curl -s -o /dev/null -w '%{http_code}\n' $U/                    # 404
curl -s -o /dev/null -w '%{http_code}\n' $U/docs                # 404
curl -s -o /dev/null -w '%{http_code}\n' -X POST $U/mcp \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}'
# esperado: 401
curl -sI http://insta-kb.leodg.dev/healthz | head -1            # 301
for i in $(seq 1 40); do curl -s -o /dev/null -w '%{http_code} ' $U/healthz; done; echo   # 429 a partir da ~7ª
```

☁️ IP real no log e nada de token:

```bash
sudo tail -3 /var/log/nginx/insta-kb.access.log | cut -d' ' -f1             # seu IP de casa
sudo grep -c -i 'authorization\|bearer' /var/log/nginx/insta-kb.access.log   # 0
docker logs insta-kb-mcp 2>&1 | grep -ci 'bearer'                            # 0
```

Depois, a [Checagem autenticada](#checagem-autenticada-curl) com
`MCP_URL=https://insta-kb.leodg.dev/mcp`. 🌐 No Muse, o endpoint **não
muda**: `https://insta-kb.leodg.dev/mcp`, mesmo token. Se ele ainda receber
403 com `server: cloudflare`, é o DNS em cache do lado dele (até 5 min).

### 3B.9 Renovação do certificado

☁️

```bash
sudo certbot renew --dry-run --cert-name insta-kb.leodg.dev
```

**Esperado:** `Congratulations, all simulated renewals succeeded` (desafio
HTTP na porta 80, agora direto na VPS).

### 3B.10 fail2ban (opcional, depois do Muse estável)

**Por quê:** complemento ao limite do Nginx contra clientes insistentes.
Bane só a 443, e só IPs diretos (quem usa os outros sites chega com IP da
Cloudflare e nunca é banido). Os arquivos estão em `deploy/oracle/fail2ban/`.

🖥️ `scp deploy/oracle/fail2ban/filter.d/insta-kb.conf deploy/oracle/fail2ban/jail.d/insta-kb.local ubuntu@<host-da-vps>:/tmp/`

☁️

```bash
sudo apt-get install -y fail2ban                    # se o 3B.1 mostrou "não instalado"
sudo cp /tmp/insta-kb.conf  /etc/fail2ban/filter.d/insta-kb.conf
sudo cp /tmp/insta-kb.local /etc/fail2ban/jail.d/insta-kb.local
rm /tmp/insta-kb.conf /tmp/insta-kb.local
sudo fail2ban-regex /var/log/nginx/insta-kb.access.log /etc/fail2ban/filter.d/insta-kb.conf | grep -E '^Lines|matched'
sudo fail2ban-client -t && sudo systemctl restart fail2ban
sudo fail2ban-client status insta-kb-mcp                         # Currently banned: 0
```

**Esperado:** o `fail2ban-regex` conta como falha só os 401/429 dos seus
testes; `Config ok`; o jail aparece. Desbanir: `sudo fail2ban-client set insta-kb-mcp unbanip <ip>`.
**Desfazer:** `sudo rm /etc/fail2ban/jail.d/insta-kb.local /etc/fail2ban/filter.d/insta-kb.conf && sudo systemctl restart fail2ban`.

### 3B.11 Rollback completo da Fase 3B

Volta ao desenho da etapa 2 (tudo atrás da Cloudflare; o Muse volta a
levar 403 do Bot Fight Mode).

```bash
# 🌐 Cloudflare: registro insta-kb de volta para laranja (proxied)
# ☁️
sudo ufw delete allow proto tcp to any port 443                 # 443 volta a ser só Cloudflare
sudo tar -C /etc -xzf "$IKB/state/nginx-antes-3b.tgz"           # vhosts como antes do 3B.3
sudo rm -f /etc/nginx/sites-enabled/origem-cloudflare.conf /etc/nginx/sites-available/origem-cloudflare.conf \
  /etc/nginx/snippets/somente-cloudflare.conf
sudo nginx -t && sudo systemctl reload nginx
# se o 3B.10 foi feito:
sudo rm -f /etc/fail2ban/jail.d/insta-kb.local /etc/fail2ban/filter.d/insta-kb.conf && sudo systemctl restart fail2ban
```

A ordem importa: **primeiro** fechar o ufw, depois restaurar o Nginx (assim
os outros sites nunca ficam abertos sem o snippet).

**Gate 3B:** `server: nginx` e IP real no log do insta-kb; 401 sem token;
404 fora de `/mcp` e `/healthz`; 429 em rajada; outro site pelo IP direto =
conexão fechada; checagem autenticada ok; renovação em ensaio ok; Muse com
`tools/list` = 2 tools.

---

## Checagem autenticada (curl)

Verifica o MCP como o Muse faria: abre a sessão com o token, lista as tools e
faz uma busca. São só comandos digitados no terminal: nenhum script vai para
a VPS (ver "Regra" no fim). O token é lido sem eco por `read -s` e chega ao
curl pelo stdin (`-H @-`), então não aparece na lista de processos nem no
histórico do shell. A saída mostra só nomes, `ok` e `mode`.

```bash
MCP_URL=http://127.0.0.1:8849/mcp     # de fora: https://insta-kb.leodg.dev/mcp
read -rsp 'Token do MCP: ' T; echo
echo "tamanho: ${#T}"                        # 64; 0 = o colar falhou (use Ctrl+Shift+V)
printf '%s' "$T" | sha256sum | cut -c1-8     # = início do MCP_AUTH_TOKEN_SHA256 da VPS
AUTH="Authorization: Bearer $T"; unset T
J='Content-Type: application/json'; A='Accept: application/json, text/event-stream'
SID=$(printf '%s\n' "$AUTH" | curl -s -D - -o /dev/null -H @- -H "$J" -H "$A" -X POST "$MCP_URL" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}' \
  | tr -d '\r' | awk -F': ' 'tolower($1)=="mcp-session-id"{print $2}')
echo "sessão: ${SID:+ok}"                     # vazio = token recusado
mcp() { printf '%s\n' "$AUTH" | curl -s -H @- -H "$J" -H "$A" -H "mcp-session-id: $SID" -X POST "$MCP_URL" -d "$1"; }
mcp '{"jsonrpc":"2.0","method":"notifications/initialized"}' >/dev/null
mcp '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | grep -o '"name":"[a-z_]*"' | sort -u
mcp '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"knowledge_search","arguments":{"query":"receita","top_k":3}}}' \
  | grep -o '"ok":[a-z]*\|"mode":"[a-z]*"' | sort -u
unset AUTH SID; unset -f mcp
```

Se a sessão vier vazia: `e3b0c442` no hash = token vazio; outro valor
diferente do da VPS = token errado (gere um novo pelo 2A.6, troque o hash no
`app.env` e rode `ikb up -d --force-recreate mcp`).

**Esperado:** `sessão: ok`; exatamente `"name":"kb_list_documents"` e
`"name":"knowledge_search"`; `"mode":"hybrid"` e `"ok":true`.

---

## Release (nova versão da imagem) e rollback

Uma imagem nova só existe depois de um merge na `main` aprovado por você. O
`release.yml` publica `sha-<commit>` e escreve a tag e o digest no *Summary*.

☁️ Trocar de versão:

```bash
cd "$IKB"
cp state/current.env state/previous.env
sed -i "s/^IMAGE_TAG=.*/IMAGE_TAG=sha-<commit-novo>/" state/current.env
ikb pull mcp && ikb up -d mcp
sleep 20; docker inspect -f '{{.State.Health.Status}}' insta-kb-mcp    # healthy
curl -s -w ' %{http_code}\n' http://127.0.0.1:8849/healthz
```

☁️ Voltar para a versão anterior (sem `exit`, que fecharia a sessão SSH):

```bash
cd "$IKB"
cp state/previous.env state/current.env
ikb up -d mcp
docker inspect -f '{{.State.Health.Status}} {{.Config.Image}}' insta-kb-mcp
```

Antes de confirmar uma troca, mostre a diferença e confirme digitando `sim`:

```bash
diff state/previous.env state/current.env; read -rp "Aplicar? (sim/não) " R; [ "$R" = sim ] && ikb up -d mcp || echo "nada aplicado"
```

## Rotação do token do Muse

1. 🖥️ Gere um token novo e calcule o hash (2A.6).
2. ☁️ No `app.env`: `MCP_AUTH_TOKEN_SHA256=<hash_novo>,<hash_antigo>`, depois `ikb up -d mcp` (recria o container com o env novo).
3. 🌐 Troque o token no Muse e teste uma busca.
4. ☁️ Deixe só `<hash_novo>` e rode `ikb up -d mcp` de novo.

Em caso de vazamento, faça os passos 2 e 4 juntos, só com o hash novo: o
token antigo deixa de valer na hora.

## Parar tudo (emergência)

```bash
ikb down                                   # MCP fora do ar; o Nginx devolve 502
sudo rm /etc/nginx/sites-enabled/insta-kb.conf && sudo nginx -t && sudo systemctl reload nginx
```

## v2 — Worker de processamento (Workers AI)

> **Só depois da v1 validada** (2A, 3 e 4 ok) e com aprovação explícita da
> v2. Nada desta seção roda sozinho. Tudo que **autentica no Instagram**
> depende do arquivo `ig.env`, que só é criado depois do **IG-gate** (v2.8).
> Antes disso: o `sync` não sobe (o compose exige o arquivo), o worker não
> tem sessão e a fila fica vazia (ninguém publica), então nenhuma
> requisição ao Instagram sai da Oracle.

O que entra: o container `insta-kb-worker` (imagem
`ghcr.io/leonardodg/insta_kb:worker-sha-<commit>`) consome a fila do vhost
`/insta_kb`, resume/classifica com o LLM principal (fallback automático),
lê tela com o modelo de visão, transcreve com Whisper remoto e grava com a
role `insta_kb_rw`. Cada chamada paga vai para a tabela `ai_usage`
(ledger). Ao atingir `WORKERS_AI_DAILY_NEURON_BUDGET` -- ou se a Cloudflare
recusar por quota -- a mensagem **volta para a fila** (não vai para a DLQ)
e o worker pausa até 00:00 UTC.

☁️ Variáveis extras da sessão (além das da seção 0):

```bash
export MQ_CONTAINER=<nome-do-container-do-rabbitmq>
export MQ_NETWORK=<rede-docker-do-rabbitmq>
```

### v2.1 IDs dos modelos e tarifas (antes de preencher o worker.env)

**Por quê:** o código não fixa modelo nenhum. Os IDs exatos e as tarifas
(neurons por milhão de tokens) vêm do catálogo da sua conta, no dia.

☁️ (o token é digitado no prompt invisível e vai por stdin; nada no histórico):

```bash
read -rp "account id: " ACC
read -rs T; for q in qwen gemma whisper vision; do
  echo "== $q"
  printf 'Authorization: Bearer %s\n' "$T" | curl -sS -H @- \
    "https://api.cloudflare.com/client/v4/accounts/$ACC/ai/models/search?search=$q" \
    | python3 -c 'import json,sys; [print(m["name"], "|", (m.get("task") or {}).get("name")) for m in json.load(sys.stdin).get("result", [])]'
done; unset T
```

**Esperado:** linhas `@cf/<autor>/<modelo> | <tarefa>`. Escolha:
- `LLM_MODEL`: o Qwen principal (tarefa *Text Generation*);
- `LLM_FALLBACK_MODEL`: o Gemma (*Text Generation*);
- `VISION_MODEL`: um modelo que aceite imagem (se o Gemma escolhido for
  multimodal, pode ser o mesmo ID);
- `WHISPER_REMOTE_MODEL`: o Whisper (*Automatic Speech Recognition*).

🌐 Tarifas: página *Workers AI → Pricing* da documentação da Cloudflare.
Para cada modelo de texto/visão anote `entrada:saída` em neurons por **M**
tokens e monte `WORKERS_AI_NEURON_RATES` (formato no `worker.env.example`).
Modelo sem tarifa usa um padrão **alto** de propósito (superestima o gasto,
nunca subestima).

**Desfazer:** nada (só leitura).

### v2.2 RabbitMQ: vhost e usuário próprios

**Por quê:** o worker não usa o vhost `/` nem o usuário de outro serviço; um
vazamento do `worker.env` só alcança a fila do insta_kb.

☁️

```bash
docker exec "$MQ_CONTAINER" rabbitmqctl add_vhost /insta_kb
openssl rand -hex 32        # copie para o gerenciador de senhas
read -rs P && printf '%s\n' "$P" | docker exec -i "$MQ_CONTAINER" rabbitmqctl add_user insta_kb; unset P
docker exec "$MQ_CONTAINER" rabbitmqctl set_permissions -p /insta_kb insta_kb \
  '^ig\..*' '^(ig\..*|amq\.default)$' '^ig\..*'
docker exec "$MQ_CONTAINER" rabbitmqctl list_permissions -p /insta_kb
```

**Esperado:** `insta_kb  ^ig\..*  ^(ig\..*|amq\.default)$  ^ig\..*` -- só as filas
`ig.*`; o `amq.default` na escrita é a exchange padrão (nome vazio), por onde
o código publica, reenfileira e manda para a DLQ.
**Desfazer:** `docker exec "$MQ_CONTAINER" rabbitmqctl delete_user insta_kb && docker exec "$MQ_CONTAINER" rabbitmqctl delete_vhost /insta_kb`.

### v2.3 Versão das imagens (MCP e worker do MESMO commit)

**Por quê:** a migration da v2 (`ai_usage`) roda pelo serviço `admin`, que
usa a imagem do MCP; as duas tags precisam vir do mesmo commit.

Pegue `sha-<commit>` e `worker-sha-<commit>` no *Summary* do **Release
image** da `main`.

☁️

🖥️ Os modelos da v2 (o `compose.yml` da v1 **não** tem o serviço `worker`:
o erro é `no such service: worker`):

```bash
scp deploy/oracle/compose.yml deploy/oracle/worker.env.example deploy/oracle/ig.env.example ubuntu@<host-da-vps>:insta-kb/
scp deploy/oracle/sql/03_worker_role.sql deploy/oracle/sql/98_rollback_worker.sql ubuntu@<host-da-vps>:insta-kb/sql/
scp -r deploy/oracle/systemd ubuntu@<host-da-vps>:insta-kb/
```

(Antes, na VPS: `cp "$IKB/compose.yml" "$IKB/compose.yml.v1"`.)

☁️ Confira `echo "[$MQ_NETWORK]"` (não pode sair `[]`) e rode **uma vez**
(o `printf` acrescenta linhas; repetir duplica):

```bash
cd "$IKB" && cp state/current.env state/previous.env
unset IMAGE_TAG WORKER_IMAGE_TAG
sed -i "s/^IMAGE_TAG=.*/IMAGE_TAG=sha-<commit>/" state/current.env
sed -i '/^WORKER_IMAGE_TAG=/d; /^MQ_NETWORK=/d' state/current.env
printf 'WORKER_IMAGE_TAG=worker-sha-<commit>\nMQ_NETWORK=%s\n' "$MQ_NETWORK" >> state/current.env
cat state/current.env
ikb --profile worker config | grep 'image:'
ikb pull mcp && ikb --profile worker pull worker
```

**Esperado:** 4 linhas no `current.env`; as linhas `image:` com o commit
novo; as duas imagens `arm64` baixadas. O MCP é recriado com a mesma versão
no v2.6 (depois da migration).
**Desfazer:** `cp state/previous.env state/current.env`.

### v2.4 Migration e role do worker

☁️

```bash
ikb --profile admin run --rm admin alembic upgrade head
ikb --profile admin run --rm admin alembic current          # esperado: b7c2e4a91f03 (head)
docker exec -i "$PG_CONTAINER" psql -U "$PG_SUPER" -d insta_kb -v ON_ERROR_STOP=1 < sql/03_worker_role.sql
docker exec -it "$PG_CONTAINER" psql -U "$PG_SUPER" -d postgres
# dentro do psql:
#   \password insta_kb_rw        (cole a senha nova; vai só o hash SCRAM)
#   \q
```

**Esperado:** `b7c2e4a91f03 (head)`; o SQL sem erro.
**Desfazer:** `sql/98_rollback_worker.sql` e
`ikb --profile admin run --rm admin alembic downgrade 86ae1c999810`.

### v2.5 Segredos do worker: `worker.env`

☁️

```bash
cd "$IKB"
install -m 600 worker.env.example worker.env
nano worker.env      # DATABASE_URL (insta_kb_rw), RABBITMQ_URL, Workers AI, modelos (v2.1), tarifas
ls -l worker.env                  # esperado: -rw-------
grep -c '<' worker.env            # esperado: 0
```

**Não** crie `ig.env` aqui (v2.8).
**Desfazer:** `shred -u worker.env`.

### v2.6 Smoke real dos modelos e subida

**Por quê:** uma chamada mínima a cada modelo (principal, fallback, visão,
Whisper) prova conta, token, IDs e formato da resposta antes de o worker
consumir de verdade. Gasta poucos neurons. Roda na imagem do **worker**
(é ela que tem ffmpeg para gerar o áudio de teste).

☁️

```bash
ikb --profile worker run --rm --no-deps worker python -m app models-smoke
```

**Esperado:** quatro linhas `OK llm|fallback|visao|whisper model=... latencia_ms=...`
(no `whisper`, o áudio é um tom: texto vazio é normal). Códigos de saída:
`2` = configuração faltando (só os NOMES aparecem) ou ffmpeg ausente;
`3` = token recusado; `4` = erro da API em algum modelo (a linha `ERRO`
diz qual; confira o ID no v2.1). O token nunca é impresso.

Subir:

```bash
ikb up -d mcp                                   # MCP na mesma versão do worker
ikb --profile worker up -d worker
docker inspect -f '{{.Config.Image}}' insta-kb-mcp insta-kb-worker   # as duas com o commit novo
ikb logs --tail 30 worker
```

**Esperado:** no log, `ig-worker consuming ig.saved` e nenhum `ERROR`. Com a fila vazia
o worker só espera. Se faltar configuração ele sai com código 2 e o log
lista os nomes.
**Desfazer:** `ikb --profile worker stop worker && ikb --profile worker rm -f worker`.

### v2.7 Acompanhar gasto e budget

☁️

```bash
ikb --profile worker run --rm --no-deps worker python -m app usage   # lê o worker.env: mostra o budget real
ikb logs --since 1h worker | grep -E 'budget|quota|fallback' || echo "sem eventos"
```

**Esperado:** `total <x> / budget 9000 neurons (estimado)`. O número é uma
**estimativa** (tokens × tarifa do `worker.env`); confira de vez em quando
contra o painel 🌐 *Workers AI → Usage*. Se o painel mostrar mais que o
ledger, aumente as tarifas ou baixe o budget.

Pausa por budget aparece no log como `budget diário esgotado ... pausa de
Ns até 00:00 UTC`; a retomada é automática. Para parar de vez: `ikb stop worker`.

### v2.8 IG-gate: sync diário dos salvos (bloqueado até liberar)

**Por quê:** o sync lista os salvos com a sessão da conta, ou seja, faz
chamada **autenticada** ao Instagram. A partir da Oracle isso só acontece
quando o IG-gate liberar. Até lá, pule esta etapa: o worker processa o que
chegar na fila.

Depois de liberado, ☁️:

```bash
cd "$IKB"
install -m 600 ig.env.example ig.env && nano ig.env        # IG_SESSIONID
ikb --profile ig run --rm --no-deps sync                   # DRY-RUN: lista, não publica
```

**Esperado:** uma linha por coleção (`N novo(s), P página(s), parou por
known|end|max_pages`) e `X a publicar (dry-run)`. Com o resultado
conferido, publique uma vez à mão: `ikb --profile ig run --rm --no-deps sync --apply`.

Com o `ig.env` presente, o worker também passa a baixar a mídia com a
sessão (mais confiável que o download anônimo). Recrie-o para ler o
arquivo: `ikb --profile worker up -d --force-recreate worker`.

Agendamento diário (opcional, também só depois do IG-gate). É um job de
**execução**, não de deploy: usa a versão fixada em `state/current.env` e
não baixa nem troca nada. 🖥️ envie `deploy/oracle/systemd/` junto com os
modelos (2A.2) e ☁️:

```bash
sudo install -m 644 "$IKB/systemd/insta-kb-sync.service" "$IKB/systemd/insta-kb-sync.timer" /etc/systemd/system/
sudo sed -i "s/<usuario-do-deploy>/$USER/; s#<pasta-do-projeto>#$IKB#g" /etc/systemd/system/insta-kb-sync.service
grep -E "^(User|WorkingDirectory|ExecStart)=" /etc/systemd/system/insta-kb-sync.service   # sem <...>; caminhos = $IKB
sudo systemd-analyze verify /etc/systemd/system/insta-kb-sync.timer
sudo systemctl daemon-reload && sudo systemctl enable --now insta-kb-sync.timer
systemctl list-timers insta-kb-sync.timer
```

**Esperado:** próxima execução ~09:00 UTC (+ até 45 min).
**Desfazer:** `sudo systemctl disable --now insta-kb-sync.timer && sudo rm /etc/systemd/system/insta-kb-sync.* && sudo systemctl daemon-reload && shred -u "$IKB/ig.env" && ikb --profile worker up -d --force-recreate worker`.

### v2.9 Rollback da v2

☁️ (a busca da v1 continua no ar o tempo todo):

```bash
sudo systemctl disable --now insta-kb-sync.timer 2>/dev/null || true
ikb --profile worker stop worker && ikb --profile worker rm -f worker
cp state/previous.env state/current.env && ikb up -d mcp
# opcional (apaga o ledger e a role do worker):
docker exec -i "$PG_CONTAINER" psql -U "$PG_SUPER" -d insta_kb -v ON_ERROR_STOP=1 < sql/98_rollback_worker.sql
ikb --profile admin run --rm admin alembic downgrade 86ae1c999810
docker volume rm insta_kb_worker_data
```

## Regra: nenhum script avulso na VPS

Operação na VPS usa só (a) comandos da CLI do projeto que já estão dentro da
imagem (`python -m app embed-smoke`, `reembed`, `models-smoke`, `usage`,
`sync-saved`) e (b) comandos
documentados neste RUNBOOK, digitados no terminal. Nenhum script é copiado
para a VPS nem versionado para uso pontual. Um script de teste pode existir
**temporariamente fora do projeto** (por exemplo em `/tmp` no Alienware),
para validar algo, e depois é apagado: nunca entra no repositório, na imagem
ou na VPS. O smoke do CI segue a mesma regra: são passos inline no
`release.yml` ou testes automatizados em `tests/`.
