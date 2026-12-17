# RUNBOOK — insta_kb v1 (busca) na Oracle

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
> não aceita exceção no plano Free. Depois da 3.5, siga a **Fase 3B**: o
> insta-kb sai do proxy (DNS only) e passa a atender na porta 8443.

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

## Fase 3B — MCP na porta própria 8443 (fora do proxy da Cloudflare)

**Por quê:** com a nuvem laranja, o **Bot Fight Mode** da Cloudflare
(plano Free) responde 403 ao Muse antes de a chamada chegar à VPS. Ele não
pode ser pulado por regra de WAF (roda fora do Ruleset Engine), e desligá-lo
afetaria todos os sites de `leodg.dev`. Saída: só o insta-kb sai da
Cloudflare (DNS cinza) e atende numa porta própria, a **8443**, aberta para
todos. A 443 da VPS continua aceitando só a Cloudflare, então os outros
sites seguem protegidos do mesmo jeito. A proteção do MCP é o token Bearer
(só o hash na VPS), o limite por IP do Nginx e o limite por token da
aplicação.

O certificado é o mesmo da 3.3 (certificado não depende de porta) e a
renovação continua pelo desafio HTTP na porta 80, que já é aberta.

Ordem pensada para não haver janela quebrada: primeiro o Nginx escuta na
8443 (ainda fechada por fora), depois abre o firewall, testa direto no IP e
só então troca o DNS.

**Endpoint final do Muse:** `https://insta-kb.leodg.dev:8443/mcp`.

### 3B.1 Preflight (só leitura)

☁️

```bash
sudo ss -lntp | grep -E ':8443\b' || echo "8443 livre"      # esperado: 8443 livre
sudo ufw status verbose | head -5                         # esperado: Status: active
sudo ufw status numbered | grep -E '\b(80|443|8443)\b'     # como estão 80/443 hoje
curl -4 -s https://ifconfig.me; echo                      # IP público da VPS (anote: <ip-da-vps>)
ls /etc/letsencrypt/live/insta-kb.leodg.dev/              # fullchain.pem privkey.pem ...
```

**PARE se:** a 8443 já estiver em uso (me chame: escolhemos outra porta).
**Desfazer:** nada (só leitura).

### 3B.2 Nginx: etapa 3 (escuta na 8443)

**Por quê:** troca o vhost do insta-kb pela etapa 3: porta 80 só para o
Certbot e redirecionamento, 443 só redireciona para a 8443 (para o nome
nunca cair no vhost de outro site) e a 8443 com `/mcp` e `/healthz`, os
mesmos limites de antes e sem bloco `real_ip` (sem Cloudflare na frente, o
IP do cliente já é o real). Nada muda nos outros sites.

🖥️ Envie o arquivo novo (do commit revisado):

```bash
scp deploy/oracle/nginx/insta-kb.stage3-8443.conf ubuntu@<host-da-vps>:/tmp/
```

☁️

```bash
cp /tmp/insta-kb.stage3-8443.conf "$IKB/nginx/"
sudo cp /etc/nginx/sites-available/insta-kb.conf "$IKB/state/insta-kb.conf.antes-3b"   # cópia para o rollback
sudo cp /tmp/insta-kb.stage3-8443.conf /etc/nginx/sites-available/insta-kb.conf && rm /tmp/insta-kb.stage3-8443.conf
sudo nginx -t && sudo systemctl reload nginx
sudo ss -lntp | grep -E ':8443\b'                         # nginx escutando na 8443
curl -s -w ' %{http_code}\n' --resolve insta-kb.leodg.dev:8443:127.0.0.1 \
  https://insta-kb.leodg.dev:8443/healthz                 # {"status":"ok"} 200
```

**Esperado:** `test is successful`; a 8443 aparece com `nginx`; `200`.
A partir daqui a URL antiga (443 via Cloudflare) responde 301 para a 8443,
que ainda está fechada por fora: o Muse já estava bloqueado, nada piora.
**Desfazer:** `sudo cp "$IKB/state/insta-kb.conf.antes-3b" /etc/nginx/sites-available/insta-kb.conf && sudo nginx -t && sudo systemctl reload nginx`.

### 3B.3 Firewall da VPS (ufw)

**Por quê:** hoje a 443 só aceita a Cloudflare e a 8443 não está liberada.
A regra abre **só** a 8443/TCP (IPv4 e IPv6); a 443 não é tocada.

☁️

```bash
sudo ufw allow proto tcp to any port 8443 comment 'insta-kb MCP (Muse)'
sudo ufw status numbered | grep 8443                       # duas linhas: v4 e (v6)
```

**Esperado:** `Rule added` e `Rule added (v6)`.
**Desfazer:** `sudo ufw delete allow proto tcp to any port 8443`.

### 3B.4 Firewall da Oracle (Security List ou NSG)

**Por quê:** a Oracle tem um firewall próprio na frente da VPS. Sem a regra
de entrada, a 8443 continua sem resposta mesmo com o ufw aberto.

🌐 OCI Console. Primeiro descubra **onde** a regra da porta 80 mora (é lá
que entra a 8443):
- *Compute → Instances → (a instância) → Attached VNICs → (a VNIC)*: se
  houver **Network security groups**, use o NSG;
- senão, *Networking → Virtual cloud networks → (a VCN) → Subnets → (a
  subnet da instância) → Security Lists → (a lista)*.

Adicione uma **Ingress Rule**:

| Campo | Valor |
|---|---|
| Stateless | desmarcado |
| Source type / Source CIDR | CIDR / `0.0.0.0/0` |
| IP Protocol | TCP |
| Source port range | (vazio = todos) |
| Destination port range | `8443` |
| Description | `insta-kb MCP (Muse)` |

Se a VCN tiver IPv6, repita com `::/0` (só se a regra da 80 também tiver).

🖥️ Teste direto no IP, **ainda com a nuvem laranja** (o `--resolve` pula o
DNS e vai na VPS):

```bash
curl -s -w ' %{http_code}\n' --resolve insta-kb.leodg.dev:8443:<ip-da-vps> \
  https://insta-kb.leodg.dev:8443/healthz                 # {"status":"ok"} 200
```

**Esperado:** `200` em até 1 s. `000` (timeout) = falta a regra da Oracle
ou do ufw.
**Desfazer:** apagar a Ingress Rule da 8443 no console.

### 3B.5 DNS: nuvem cinza (DNS only)

**Por quê:** com a nuvem cinza, o nome aponta direto para a VPS e o Bot
Fight Mode deixa de estar no caminho. Só o registro `insta-kb` muda; os
outros sites continuam laranja.

🌐 Cloudflare → DNS → registro `A` `insta-kb` → **DNS only** (nuvem
cinza), mesmo IP da VPS. TTL Auto.

🖥️

```bash
dig +short insta-kb.leodg.dev @1.1.1.1                    # <ip-da-vps> (não 104.x/172.x)
```

Se o seu PC ainda mostrar os IPs da Cloudflare, é cache local: espere até
5 min ou rode `resolvectl flush-caches`.
**Desfazer:** voltar a nuvem para laranja.

### 3B.6 Testes de fora

🖥️ Num terminal novo:

```bash
U=https://insta-kb.leodg.dev:8443
curl -s -w ' %{http_code}\n' $U/healthz                         # {"status":"ok"} 200
curl -sI $U/healthz | grep -i '^server'                         # server: nginx (não cloudflare)
curl -s -o /dev/null -w '%{http_code}\n' $U/                    # 404
curl -s -o /dev/null -w '%{http_code}\n' $U/docs                # 404
curl -s -o /dev/null -w '%{http_code}\n' -X POST $U/mcp \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}'
# esperado: 401
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' http://insta-kb.leodg.dev/healthz
# esperado: 301 https://insta-kb.leodg.dev:8443/healthz
# abuso: 40 requisições rápidas no /healthz (burst 5) -> 429 a partir da ~7ª
for i in $(seq 1 40); do curl -s -o /dev/null -w '%{http_code} ' $U/healthz; done; echo
```

☁️ IP real no log (sem Cloudflare, é o seu IP de casa) e nada de token:

```bash
sudo tail -3 /var/log/nginx/insta-kb.access.log | cut -d' ' -f1
sudo grep -c -i 'authorization\|bearer' /var/log/nginx/insta-kb.access.log   # 0
docker logs insta-kb-mcp 2>&1 | grep -ci 'bearer'                            # 0
```

Depois, a [Checagem autenticada](#checagem-autenticada-curl) com
`MCP_URL=https://insta-kb.leodg.dev:8443/mcp`: `sessão: ok`, as 2 tools,
`"mode":"hybrid"` e `"ok":true`.

### 3B.7 Renovação do certificado continua funcionando

**Por quê:** a renovação usa o desafio HTTP na porta 80, que agora chega
direto na VPS (sem Cloudflare). O ensaio prova isso sem gastar limite.

☁️

```bash
sudo certbot renew --dry-run --cert-name insta-kb.leodg.dev
```

**Esperado:** `Congratulations, all simulated renewals succeeded`.
**Desfazer:** nada (ensaio).

### 3B.8 Conector do Muse

🌐 No conector MCP do Muse, troque a URL para
`https://insta-kb.leodg.dev:8443/mcp` (o token continua o mesmo, como
`Authorization: Bearer`). Testes da Fase 4: `tools/list` com exatamente as
2 tools; resposta < 15 s; funciona com o Alienware desligado. No log do
☁️ `insta-kb-mcp` a chamada aparece com `200`; se o Muse ainda receber 403
com `server: cloudflare`, o DNS do lado dele ainda está em cache (TTL de até
5 min).

### 3B.9 Rollback completo da Fase 3B

Volta ao desenho da etapa 2 (atrás da Cloudflare, 443). Lembre que nele o
Muse volta a levar 403 do Bot Fight Mode.

```bash
# 🌐 Cloudflare: registro insta-kb de volta para laranja (proxied)
# ☁️
sudo cp "$IKB/state/insta-kb.conf.antes-3b" /etc/nginx/sites-available/insta-kb.conf
sudo nginx -t && sudo systemctl reload nginx
sudo ufw delete allow proto tcp to any port 8443
# 🌐 OCI: apagar a Ingress Rule da 8443
```

**Gate 3B:** 8443 com `server: nginx` e IP real no log; 401 sem token; 404
fora de `/mcp` e `/healthz`; 429 em rajada; checagem autenticada ok;
renovação em ensaio ok; Muse com `tools/list` = 2 tools.

---

## Checagem autenticada (curl)

Verifica o MCP como o Muse faria: abre a sessão com o token, lista as tools e
faz uma busca. São só comandos digitados no terminal: nenhum script vai para
a VPS (ver "Regra" no fim). O token é lido sem eco por `read -s` e chega ao
curl pelo stdin (`-H @-`), então não aparece na lista de processos nem no
histórico do shell. A saída mostra só nomes, `ok` e `mode`.

```bash
MCP_URL=http://127.0.0.1:8849/mcp     # de fora (Fase 3B): https://insta-kb.leodg.dev:8443/mcp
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

## Regra: nenhum script avulso na VPS

Operação na VPS usa só (a) comandos da CLI do projeto que já estão dentro da
imagem (`python -m app embed-smoke`, `python -m app reembed`) e (b) comandos
documentados neste RUNBOOK, digitados no terminal. Nenhum script é copiado
para a VPS nem versionado para uso pontual. Um script de teste pode existir
**temporariamente fora do projeto** (por exemplo em `/tmp` no Alienware),
para validar algo, e depois é apagado: nunca entra no repositório, na imagem
ou na VPS. O smoke do CI segue a mesma regra: são passos inline no
`release.yml` ou testes automatizados em `tests/`.
