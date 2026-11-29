# gdrive-connector

Conector reutilizável de **Google Drive** para projetos Python.

O pacote traz três coisas:

| Módulo | O que é |
|---|---|
| `base.py` | O **contrato** `ClienteDrive` e os modelos `DriveFolder` e `DriveItem` |
| `google_drive.py` | O cliente que fala com o Google: OAuth, pastas, arquivos e metadados |
| `memory_client.py` | O cliente em **memória**, para testar regra de negócio sem rede |

Nenhuma regra de negócio mora aqui: o conector sabe falar com o Drive, e quem
compõe o nome da pasta, quem organiza os arquivos e quem interpreta o
conteúdo é o projeto consumidor.

> O pacote foi extraído da camada de integração do **Conversor**
> (`integrations/google_drive.py` e `integrations/base.py`), generalized para
> não carregar o domínio de nenhum projeto: empresas, CNPJ, competência e
> SPED não entram no código.

---

## 1. Instalação

```powershell
pip install gdrive-connector
```

Ou, a partir do código:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

Dependências: `google-api-python-client`, `google-auth-oauthlib` e `httpx`.
Python 3.12 ou superior.

---

## 2. Configuração

O conector **não carrega configuração própria**: cada projeto consumidor
informa o seu arquivo de credenciais, o seu arquivo de token e o seu escopo.

```python
from gdrive_connector import GoogleDriveClient

cliente = GoogleDriveClient(
    credentials_path="client_secret.json",
    token_path="var/google_token.json",
    scopes=["https://www.googleapis.com/auth/drive.readonly"],
    root_folder_id="ID_DA_PASTA_RAIZ",
    redirect_uri="http://localhost:8080/",
)
```

A configuração explícita tem a precedência. Sem ela, o cliente lê o ambiente:

| Variável | O que é | Padrão |
|----------|---------|--------|
| `GDRIVE_CREDENTIALS_PATH` | Arquivo de credenciais OAuth do Google | — |
| `GDRIVE_TOKEN_PATH` | Arquivo onde o token é gravado | — |
| `GDRIVE_SCOPES` | Escopos pedidos, separados por vírgula | `drive.file` |
| `GDRIVE_ROOT_FOLDER_ID` | Pasta onde as pastas criadas nascem | raiz da conta |
| `GDRIVE_REDIRECT_URI` | URI de retorno da autorização | `http://localhost:8080/` |

O `.env.example` traz os mesmos nomes, para um projeto que use `python-dotenv`.

### Os escopos

| Escopo | Alcança | Quando usar |
|--------|---------|-------------|
| `drive.file` | Só o que o conector criou | Padrão: o mais seguro |
| `drive.readonly` | A conta inteira, em leitura | Ler o que o **cliente** soltou na pasta |
| `drive` | A conta inteira, leitura e escrita | Escrever no Drive de outra conta |

---

## 3. Autorização

A autorização é o fluxo **OAuth com servidor local**: o navegador abre a tela
de consentimento do Google e o retorno chega a um servidor que só aceita
`localhost`, `127.0.0.1` e `::1`.

```python
cliente.autorizar()          # abre o navegador e grava o token
cliente.autorizado           # True quando há token renovável em disco
```

O passo a passo para criar o cliente OAuth está em
[Google Cloud Console](https://console.cloud.google.com/apis/credentials):
ative a **Google Drive API**, crie um cliente **OAuth** do tipo *Área de
trabalho* (ou *Aplicativo da Web*, com a URI de redirecionamento cadastrada) e
baixe o JSON. O arquivo `client_secret_*.json` **nunca** deve ser versionado.

**O token se renova sozinho.** O arquivo em disco traz o token de renovação;
quando o token de acesso expira, ele é renovado e regravado, e a operação
segue sem intervenção. Quando a renovação falha, o erro é
`AuthenticationError`: é preciso autorizar de novo.

---

## 4. Uso

```python
from gdrive_connector import GoogleDriveClient

cliente = GoogleDriveClient()
cliente.autorizar()

# Pastas
pasta = cliente.criar_pasta("Relatorios", pai_id="ID_DA_PASTA")
for item in cliente.listar_pastas(pasta.id):
    print(item.name, item.web_url)

# Busca por nome (recursiva)
achados = cliente.buscar_por_nome("2025-01 EMPRESA.TXT")

# Arquivos: listar, ler e escrever
for item in cliente.listar_arquivos(pasta.id):
    print(item.name, item.size, item.md5_checksum, item.modified_time)

conteudo = cliente.baixar_arquivo("ID_DO_ARQUIVO")
texto = cliente.baixar_texto("ID_DO_ARQUIVO")
dados = cliente.baixar_json("ID_DO_ARQUIVO")

identificador = cliente.enviar_arquivo("relatorio.json", b'{"a": 1}', pasta.id)

# Mover e renomear
cliente.renomear_e_mover(identificador, "relatorio-2025-01.json", outra_pasta.id)
```

### O contrato

| Operação | O que faz |
|----------|-----------|
| `criar_pasta(nome, pai_id=None)` | Cria uma pasta e devolve `DriveFolder` |
| `obter_pasta(pasta_id)` | Consulta a pasta; `None` quando ela não está mais ativa |
| `listar_pastas(pai_id=None)` | Lista as pastas filhas diretas |
| `listar_arquivos(pasta_id)` | Lista os arquivos da pasta, sem as subpastas |
| `listar_subpastas(pasta_id)` | Lista as subpastas |
| `listar_itens(pasta_id)` | Lista arquivos e subpastas |
| `buscar_por_nome(nome, pai_id=None)` | Busca recursiva pelo nome |
| `renomear_pasta` / `renomear_arquivo` | Muda o nome |
| `mover_pasta` / `mover_arquivo` | Move para outra pasta |
| `renomear_e_mover` | Faz os dois de uma vez |
| `excluir_pasta(pasta_id)` | Manda a pasta para a lixeira |
| `obter_arquivo(arquivo_id)` | Metadados: id, nome, tipo, tamanho, MD5, data |
| `baixar_arquivo` / `baixar_texto` / `baixar_json` | Lê o conteúdo |
| `enviar_arquivo(nome, conteudo, pasta_id)` | Grava um arquivo |
| `autorizar()` / `autorizado` | O fluxo de autorização e o seu estado |

---

## 5. Testar sem o Google

O `MemoryDriveClient` implementa o mesmo contrato, em memória: ele guarda as
pastas e os arquivos num dicionário e não faz uma única chamada de rede.

```python
from gdrive_connector import MemoryDriveClient

cliente = MemoryDriveClient()
cliente.autorizar()

pasta = cliente.criar_pasta("Relatorios")
identificador = cliente.enviar_arquivo("relatorio.json", b'{"a": 1}', pasta.id)

assert cliente.baixar_json(identificador) == {"a": 1}
assert cliente.buscar_por_nome("relatorio.json")
```

Ele é o que permite ao projeto consumidor testar a própria regra de negócio —
a pasta do cliente, o arquivo da competência, o recibo de leitura — sem
credencial e sem rede.

---

## 6. Erros

Todas as exceções descendem de `GDriveError`:

| Exceção | Quando |
|---------|--------|
| `ConfigurationError` | Credenciais ausentes ou inválidas, URI de redirecionamento fora da máquina |
| `AuthenticationError` | Sem autorização, token expirado, refresh recusado |
| `NotFoundError` | O item não existe (ou foi para a lixeira) |
| `PermissionDeniedError` | O escopo não cobre a operação |
| `TransientError` | Limite de taxa ou falha passageira |

O código HTTP do Google decide a exceção: `401` é autenticação, `403` é
permissão, `404` é inexistência e `429` é limite de taxa.

---

## 7. Segurança

| Item | Como fica |
|------|-----------|
| Escopo | `drive.file` por padrão: só o que o conector criou. `drive` dá acesso à conta inteira — é decisão do escritório, não do conector |
| Token | Em disco, no caminho que o projeto consumidor escolhe, com permissão de leitura só para o dono (no Windows, pela permissão da pasta) |
| Credenciais | O `client_secret_*.json` **nunca** é versionado |
| Servidor de retorno | Aceita apenas `localhost`, `127.0.0.1` e `::1`; nunca é exposto para a rede |
| CSRF | O `state` da autorização é conferido com o devolvido: um código injetado por outro site é descartado |

---

## 8. Desenvolvimento

```powershell
python -m pytest          # a suíte
ruff check .              # o lint
ruff format .             # o formatador
mypy src                  # os tipos
```

Os testes não tocam na rede: o cliente em memória cobre o contrato inteiro, e o
cliente do Google é testado com um serviço falso, que devolve páginas e erros
como o Google devolveria.

## Licença

MIT.
