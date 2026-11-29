"""Cliente do Google Drive: autorização OAuth e chamadas REST.

Este módulo é a fronteira com o serviço externo: ele cuida da autorização, do
token em disco e das operações de arquivo e pasta. Nenhuma regra de negócio
mora aqui — quem compõe nomes, quem organiza e quem interpreta o conteúdo é o
projeto consumidor.

**A configuração vem do consumidor.** O caminho das credenciais, o caminho do
token, os escopos, a pasta raiz e a URI de redirecionamento são todos
parâmetros: cada projeto cliente usa os seus. As variáveis de ambiente
(`GDRIVE_*`) são a opção padrão, e a configuração explícita tem a precedência.

**O token é renovado sozinho.** O arquivo em disco traz o token de
renovação; quando o token de acesso expira, ele é renovado e regravado, e a
operação segue sem intervenção.
"""

from __future__ import annotations

import io
import json
import mimetypes
import os
import socket
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from gdrive_connector.base import ClienteDrive, DriveFolder, DriveItem
from gdrive_connector.exceptions import (
    AuthenticationError,
    ConfigurationError,
    GDriveError,
    NotFoundError,
    PermissionDeniedError,
    TransientError,
)

#: Escopo padrão: alcança apenas os arquivos criados pelo próprio conector.
ESCOPO_PADRAO = "https://www.googleapis.com/auth/drive.file"

#: MIME type de uma pasta do Google Drive.
MIME_PASTA = "application/vnd.google-apps.folder"

#: Hosts aceitos para o servidor de retorno da autorização. O retorno do
#: Google acontece na máquina do usuário; nada é exposto para a rede.
HOSTS_DE_LOOPBACK = ("localhost", "127.0.0.1", "::1")

#: Tempo, em segundos, que a autorização espera pelo retorno do Google.
TEMPO_ESPERA_AUTORIZACAO = 300

#: URI de redirecionamento padrão: o servidor local que recebe o retorno.
REDIRECIONAMENTO_PADRAO = "http://localhost:8080/"

#: Campos do item pedidos ao Drive.
CAMPOS_DO_ITEM = "id,name,mimeType,size,md5Checksum,modifiedTime,webViewLink,parents,trashed"

#: Variáveis de ambiente lidas quando a configuração não é dada explicitamente.
ENV_CREDENCIAIS = "GDRIVE_CREDENTIALS_PATH"
ENV_TOKEN = "GDRIVE_TOKEN_PATH"
ENV_ESCOPOS = "GDRIVE_SCOPES"
ENV_PASTA_RAIZ = "GDRIVE_ROOT_FOLDER_ID"
ENV_REDIRECIONAMENTO = "GDRIVE_REDIRECT_URI"


def state_confere(esperado: str | None, recebido: str | None) -> bool:
    """Confere o `state` da autorização com o que o Google devolveu.

    O `state` liga a autorização iniciada à resposta recebida. Sem essa
    conferência, um site aberto no navegador da estação poderia injetar um
    código de autorização de outra conta (RFC 6749, seção 10.12).

    Args:
        esperado: Estado gerado na autorização.
        recebido: Estado devolvido pelo Google.

    Returns:
        Verdadeiro quando os dois estados conferem.
    """
    if esperado is None:
        return False
    return recebido == esperado


def _mimetype_do_arquivo(nome: str) -> str:
    """Devolve o tipo do conteúdo de um arquivo, pelo nome.

    O Drive usa o tipo para decidir como o arquivo é exibido: um `.json` como
    texto e um `.xls` como planilha. Quando o nome não diz nada, o tipo
    genérico é o que resta.
    """
    tipo, _ = mimetypes.guess_type(nome)
    return tipo or "application/octet-stream"


class _ManipuladorRetorno(BaseHTTPRequestHandler):
    """Captura o retorno da autorização do Google.

    O `state` gerado na autorização é conferido com o recebido: sem essa
    conferência, um site aberto no navegador da estação poderia injetar um
    código de autorização de outra conta (RFC 6749, seção 10.12).
    """

    #: Estado gerado na autorização, que precisa voltar no retorno.
    state_esperado: str | None = None

    #: Código de autorização recebido do Google.
    codigo: str | None = None

    #: Erro informado pelo Google, quando o usuário recusa o acesso.
    erro: str | None = None

    #: Evento sinalizado quando o retorno do Google é recebido.
    evento: threading.Event | None = None

    #: Tempo, em segundos, que uma conexão ociosa pode ficar aberta.
    timeout = 30

    def do_GET(self) -> None:  # noqa: N802 - nome imposto pela biblioteca
        """Recebe o retorno do Google e devolve uma página de confirmação."""
        parametros = parse_qs(urlparse(self.path).query)

        erro = parametros.get("error", [""])[0]
        codigos = parametros.get("code", [])

        if not erro and not codigos:
            # Requisição sem retorno (favicon, por exemplo): não é o callback.
            self._responder(b"ok")
            return

        if erro:
            _ManipuladorRetorno.erro = erro

        if codigos:
            _ManipuladorRetorno.codigo = codigos[0]

        estado = parametros.get("state", [""])[0]
        if not state_confere(_ManipuladorRetorno.state_esperado, estado):
            _ManipuladorRetorno.codigo = None
            _ManipuladorRetorno.erro = "state_invalido"

        if _ManipuladorRetorno.erro:
            corpo = b"Autorizacao nao concluida. Volte ao terminal."
        else:
            corpo = b"Autorizacao concluida. Feche esta janela e volte ao terminal."

        self._responder(corpo)

        if _ManipuladorRetorno.evento is not None:
            _ManipuladorRetorno.evento.set()

    def _responder(self, corpo: bytes) -> None:
        """Envia a resposta ao navegador."""
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def log_message(self, formato: str, *args: Any) -> None:
        """Silencia o log de acesso do servidor de retorno."""


class _ServidorRetorno(ThreadingHTTPServer):
    """Servidor local que recebe o retorno da autorização.

    Cada conexão é atendida em uma thread própria: o navegador abre conexões
    que ficam abertas sem enviar requisição alguma, e um servidor de uma
    requisição só ficaria preso nelas, sem atender o callback do Google.
    """

    #: As threads ociosas não impedem o encerramento do processo.
    daemon_threads = True


class GoogleDriveClient(ClienteDrive):
    """Cliente do Google Drive por OAuth.

    A pasta raiz é a que serve de base para o trabalho: quando ela não é
    informada, as pastas criadas nascem na raiz da conta do Google.
    """

    def __init__(
        self,
        credentials_path: Path | str | None = None,
        token_path: Path | str | None = None,
        scopes: list[str] | None = None,
        root_folder_id: str | None = None,
        redirect_uri: str | None = None,
    ) -> None:
        """Prepara o cliente.

        Args:
            credentials_path: Arquivo de credenciais OAuth do Google. Sem ele,
                a variável `GDRIVE_CREDENTIALS_PATH` é usada.
            token_path: Arquivo onde o token é gravado. Sem ele,
                `GDRIVE_TOKEN_PATH` é usada.
            scopes: Escopos pedidos ao Google. Sem eles, `GDRIVE_SCOPES` é
                usada, e o escopo mínimo é o padrão.
            root_folder_id: Pasta onde as pastas criadas nascem. Sem ela,
                `GDRIVE_ROOT_FOLDER_ID` é usada.
            redirect_uri: URI de retorno do fluxo de autorização. Sem ela,
                `GDRIVE_REDIRECT_URI` é usada, e a porta 8080 é o padrão.
        """
        self.credentials_path = Path(
            credentials_path
            if credentials_path is not None
            else os.environ.get(ENV_CREDENCIAIS, "")
        )
        self.token_path = Path(
            token_path if token_path is not None else os.environ.get(ENV_TOKEN, "")
        )
        self.scopes = scopes or _escopos_do_ambiente()
        self.root_folder_id = (
            root_folder_id if root_folder_id is not None else os.environ.get(ENV_PASTA_RAIZ)
        )
        self.redirect_uri = (
            redirect_uri
            if redirect_uri is not None
            else os.environ.get(ENV_REDIRECIONAMENTO, REDIRECIONAMENTO_PADRAO)
        )

    # ------------------------------------------------------------------
    # Autorização
    # ------------------------------------------------------------------

    @property
    def autorizado(self) -> bool:
        """Indica se existe um token utilizável em disco.

        O token é lido direto do arquivo: interessa apenas saber se ele
        carrega a chave de renovação, sem depender do estado da sessão.
        """
        if not self.token_path.exists():
            return False
        try:
            conteudo = json.loads(self.token_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        return bool(conteudo.get("refresh_token"))

    def autorizar(self) -> None:
        """Executa o fluxo de autorização e grava o token em disco.

        O navegador é aberto na tela de consentimento do Google; o retorno
        chega ao servidor local, que fica em espera durante a autorização.

        Raises:
            AuthenticationError: Quando o usuário recusa o acesso, quando o
                `state` não confere ou quando a autorização não chega a tempo.
            ConfigurationError: Quando a URI de redirecionamento não aponta
                para a própria máquina.
        """
        self._conferir_host_de_loopback()

        flow = self._criar_flow()
        url, state = flow.authorization_url(
            access_type="offline",
            include_granted_scopes="true",
            prompt="consent",
        )

        self._conferir_uri_de_redirecionamento(url)

        codigo = self._aguardar_codigo(url, state)
        try:
            self._trocar_codigo_por_token(flow, codigo)
        except Exception as erro:  # noqa: BLE001 - a falha vira erro do conector
            raise AuthenticationError(
                "Não foi possível concluir a autorização do Google Drive. "
                "Verifique se a URI de redirecionamento está cadastrada no Google Cloud."
            ) from erro

        self._gravar_token(flow.credentials.to_json())

    @staticmethod
    def _trocar_codigo_por_token(flow: Any, codigo: str) -> None:
        """Troca o código de autorização por um token.

        O Google pode conceder escopo **maior** que o pedido: é o que acontece
        quando a conta já tinha `drive.file` e passa a pedir `drive`. Nesses
        casos, o `oauthlib` transforma a diferença em aviso, e o aviso
        interrompe a troca do token — mesmo com a autorização concedida. A
        comparação relaxada é o caminho que a biblioteca prevê para esse caso.
        """
        anterior = os.environ.get("OAUTHLIB_RELAX_TOKEN_SCOPE")
        os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"
        try:
            flow.fetch_token(code=codigo)
        finally:
            if anterior is None:
                os.environ.pop("OAUTHLIB_RELAX_TOKEN_SCOPE", None)
            else:
                os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = anterior

    def _conferir_host_de_loopback(self) -> None:
        """Recusa uma URI de redirecionamento que não seja da própria máquina.

        A conferência vem antes de qualquer chamada de rede: uma URI que não
        aponta para a máquina local não deve chegar ao Google.
        """
        host = urlparse(self.redirect_uri).hostname or ""
        if host not in HOSTS_DE_LOOPBACK:
            raise ConfigurationError(
                f"A URI de redirecionamento '{self.redirect_uri}' não aponta para a "
                "própria máquina. O retorno da autorização do Google só é aceito em "
                "localhost, 127.0.0.1 ou ::1."
            )

    def _gravar_token(self, conteudo: str) -> None:
        """Grava o token em disco.

        Em Linux e macOS o arquivo fica legível apenas pelo dono. No Windows,
        onde `chmod` só alterna o atributo *somente leitura*, a proteção vem
        das permissões da pasta, que é do usuário.
        """
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        self.token_path.write_text(conteudo, encoding="utf-8")
        try:
            self.token_path.chmod(0o600)
        except OSError:  # pragma: no cover - sistema sem controle de permissão
            pass

    def _conferir_uri_de_redirecionamento(self, url_autorizacao: str) -> None:
        """Confere se o Google aceita a URI de redirecionamento configurada.

        O Google recusa a URI de redirecionamento que não esteja cadastrada no
        Console do Cloud. A recusa só aparece na tela de erro do navegador, o
        que deixaria o usuário sem saber o que corrigir. Esta conferência
        antecipa o recado.
        """
        try:
            resposta = httpx.get(url_autorizacao, follow_redirects=True, timeout=30)
        except httpx.HTTPError:
            return

        if "redirect_uri_mismatch" not in resposta.text:
            return

        raise ConfigurationError(
            f"O Google recusou a URI de redirecionamento '{self.redirect_uri}'. "
            "Cadastre essa URI em 'APIs e Serviços > Credenciais' > seu cliente OAuth > "
            "URIs de redirecionamento autorizados, e ajuste a URI de redirecionamento."
        )

    def _aguardar_codigo(self, url_autorizacao: str, state: str) -> str:
        """Abre o navegador e espera o Google devolver o código de autorização."""
        partes = urlparse(self.redirect_uri)
        host = partes.hostname or "localhost"
        porta = partes.port or 80

        _ManipuladorRetorno.codigo = None
        _ManipuladorRetorno.erro = None
        _ManipuladorRetorno.state_esperado = state
        evento = threading.Event()
        _ManipuladorRetorno.evento = evento

        servidor = self._abrir_servidor(host, porta)
        thread = threading.Thread(target=servidor.serve_forever, daemon=True)
        thread.start()

        try:
            try:
                webbrowser.open(url_autorizacao, new=1, autoraise=True)
            except Exception:  # pragma: no cover - depende do ambiente
                pass

            evento.wait(TEMPO_ESPERA_AUTORIZACAO)
        finally:
            servidor.shutdown()
            servidor.server_close()
            thread.join(timeout=5)
            _ManipuladorRetorno.evento = None
            _ManipuladorRetorno.state_esperado = None

        if _ManipuladorRetorno.erro == "access_denied":
            raise AuthenticationError(
                "Você recusou o acesso ao Google Drive. Nenhuma pasta será criada."
            )
        if _ManipuladorRetorno.erro == "state_invalido":
            raise AuthenticationError(
                "A resposta do Google não corresponde à autorização iniciada. Tente novamente."
            )
        if _ManipuladorRetorno.erro:
            raise AuthenticationError(
                f"O Google recusou a autorização: {_ManipuladorRetorno.erro}."
            )
        if not _ManipuladorRetorno.codigo:
            raise AuthenticationError(
                "A autorização do Google Drive não foi concluída a tempo. Tente novamente."
            )
        return _ManipuladorRetorno.codigo

    def _abrir_servidor(self, host: str, porta: int) -> Any:
        """Abre o servidor local que recebe o retorno da autorização."""
        if host not in HOSTS_DE_LOOPBACK:
            raise ConfigurationError(
                f"A URI de redirecionamento '{self.redirect_uri}' não aponta para a "
                "própria máquina. O retorno da autorização do Google só é aceito em "
                "localhost, 127.0.0.1 ou ::1."
            )

        endereco: tuple[Any, ...] = (host, porta)
        familia = socket.AF_INET
        if host == "::1":
            familia = socket.AF_INET6
            endereco = (host, porta, 0, 0)

        servidor = _ServidorRetorno(endereco, _ManipuladorRetorno, bind_and_activate=False)
        servidor.address_family = familia
        try:
            servidor.server_bind()
            servidor.server_activate()
        except OSError as erro:
            servidor.server_close()
            raise ConfigurationError(
                f"Não foi possível abrir a porta {porta} para o retorno da autorização: {erro}. "
                "Feche o programa que usa essa porta ou mude a URI de redirecionamento."
            ) from erro

        return servidor

    def _criar_flow(self) -> Any:
        """Monta o fluxo de autorização a partir do arquivo de credenciais."""
        if not self.credentials_path.exists():
            raise ConfigurationError(
                f"Arquivo de credenciais do Google não encontrado em "
                f"'{self.credentials_path}'. "
                f"Configure {ENV_CREDENCIAIS} com o caminho correto."
            )

        try:
            configuracao = json.loads(self.credentials_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as erro:
            raise ConfigurationError(
                f"Não foi possível ler as credenciais do Google em "
                f"'{self.credentials_path}': {erro}"
            ) from erro

        try:
            from google_auth_oauthlib.flow import Flow
        except ImportError as erro:  # pragma: no cover - dependência declarada
            raise ConfigurationError(
                "A biblioteca do Google não está instalada. "
                "Instale as dependências do pacote (google-auth-oauthlib)."
            ) from erro

        try:
            return Flow.from_client_config(
                configuracao,
                scopes=self.scopes,
                redirect_uri=self.redirect_uri,
            )
        except ValueError as erro:
            raise ConfigurationError(
                f"O arquivo de credenciais '{self.credentials_path}' não é um cliente "
                "OAuth válido. Baixe o arquivo em 'APIs e Serviços > Credenciais' > "
                "seu cliente OAuth > Baixar JSON."
            ) from erro

    def _credenciais(self) -> Any:
        """Lê o token gravado em disco, renovando-o quando necessário."""
        try:
            from google.oauth2.credentials import Credentials
        except ImportError as erro:  # pragma: no cover - dependência declarada
            raise ConfigurationError(
                "A biblioteca do Google não está instalada. "
                "Instale as dependências do pacote (google-auth)."
            ) from erro

        try:
            credenciais = Credentials.from_authorized_user_file(str(self.token_path), self.scopes)
        except (OSError, ValueError) as erro:
            raise AuthenticationError(
                f"Não foi possível ler o token do Google em '{self.token_path}': {erro}"
            ) from erro

        if credenciais.expired and credenciais.refresh_token:
            from google.auth.transport.requests import Request

            try:
                credenciais.refresh(Request())
            except Exception as erro:  # noqa: BLE001 - a falha vira erro do conector
                raise AuthenticationError(
                    "A autorização do Google Drive expirou. Autorize o cliente de novo."
                ) from erro
            self._gravar_token(credenciais.to_json())

        return credenciais

    def _servico(self) -> Any:
        """Monta o serviço do Drive a partir do token."""
        credenciais = self._credenciais()
        if not credenciais.valid:
            raise AuthenticationError("O Google Drive não está autorizado. Autorize o cliente.")

        try:
            from googleapiclient.discovery import build
        except ImportError as erro:  # pragma: no cover - dependência declarada
            raise ConfigurationError(
                "A biblioteca do Google não está instalada. "
                "Instale as dependências do pacote (google-api-python-client)."
            ) from erro

        return build("drive", "v3", credentials=credenciais, cache_discovery=False)

    # ------------------------------------------------------------------
    # Pastas
    # ------------------------------------------------------------------

    def criar_pasta(self, nome: str, pai_id: str | None = None) -> DriveFolder:
        """Cria uma pasta no Drive e devolve o identificador e o endereço.

        Args:
            nome: Nome da pasta a criar.
            pai_id: Pasta onde a nova pasta nasce. Quando ausente, a pasta é
                criada na raiz configurada.

        Raises:
            GDriveError: Quando o Google recusa a criação.
        """
        servico = self._servico()
        corpo: dict[str, Any] = {"name": nome, "mimeType": MIME_PASTA}
        pai = pai_id if pai_id is not None else self.root_folder_id
        if pai:
            corpo["parents"] = [pai]

        try:
            pasta = servico.files().create(body=corpo, fields="id,name,webViewLink").execute()
        except Exception as erro:  # noqa: BLE001 - a falha vira erro do conector
            raise _erro_do_google(
                erro,
                "Não foi possível criar a pasta no Google Drive. "
                "Verifique as permissões da conta e tente novamente.",
            ) from erro

        return DriveFolder(
            id=pasta["id"],
            name=pasta.get("name", nome),
            web_url=pasta.get("webViewLink", ""),
        )

    def obter_pasta(self, pasta_id: str) -> DriveFolder | None:
        """Consulta uma pasta pelo identificador.

        Uma pasta que não existe mais ou que está na lixeira é devolvida como
        ``None``. Os demais erros são levantados como erro do conector, para
        que a falha não seja confundida com uma pasta que sumiu.

        Args:
            pasta_id: Identificador da pasta no Google Drive.

        Returns:
            A pasta encontrada, ou ``None`` quando ela não está mais ativa.

        Raises:
            GDriveError: Quando o Google recusa a consulta por outro motivo
                que não seja a pasta ausente.
        """
        servico = self._servico()
        try:
            pasta = (
                servico.files()
                .get(
                    fileId=pasta_id,
                    fields="id,name,webViewLink,mimeType,trashed",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except Exception as erro:  # noqa: BLE001 - a falha vira erro do conector
            if _status_do_erro(erro) == 404:
                return None
            raise _erro_do_google(
                erro,
                "Não foi possível consultar a pasta no Google Drive. "
                "Verifique as permissões da conta e tente novamente.",
            ) from erro

        if pasta.get("trashed") is True:
            return None
        if pasta.get("mimeType") not in (None, MIME_PASTA):
            return None

        return DriveFolder(
            id=pasta["id"],
            name=pasta.get("name", ""),
            web_url=pasta.get("webViewLink", ""),
        )

    def listar_pastas(self, pai_id: str | None = None) -> list[DriveFolder]:
        """Lista as pastas ativas que são filhas diretas da pasta informada.

        A listagem percorre todas as páginas do Drive: a busca por nome
        precisa ver todas as pastas da conta.

        Args:
            pai_id: Pasta onde as pastas são procuradas. Quando ausente, a
                listagem é feita na raiz configurada.

        Returns:
            As pastas filhas diretas, na ordem em que o Google devolve.

        Raises:
            GDriveError: Quando o Google recusa a listagem.
        """
        pai = pai_id if pai_id is not None else (self.root_folder_id or "root")
        consulta = f"'{pai}' in parents and mimeType = '{MIME_PASTA}' and trashed = false"

        return [
            DriveFolder(id=item.id, name=item.name, web_url=item.web_url)
            for item in self._listar(consulta, "id,name,webViewLink")
        ]

    def renomear_pasta(self, pasta_id: str, nome: str) -> None:
        """Muda o nome de uma pasta, sem trocar a pasta dela.

        Args:
            pasta_id: Identificador da pasta do Google Drive.
            nome: Novo nome da pasta.

        Raises:
            GDriveError: Quando o Google recusa a renomeação.
        """
        self._atualizar_item(pasta_id, {"name": nome})

    def mover_pasta(self, pasta_id: str, destino_id: str, origem_id: str | None = None) -> None:
        """Move uma pasta para outra.

        Quando a pasta de origem não é informada, ela sai de onde estiver.

        Args:
            pasta_id: Identificador da pasta do Google Drive.
            destino_id: Pasta de destino.
            origem_id: Pasta de origem, quando a pasta precisa sair dela.

        Raises:
            GDriveError: Quando o Google recusa a movimentação.
        """
        if origem_id is None:
            origem_id = self._pai_atual(pasta_id)
        self._atualizar_item(
            pasta_id,
            {},
            addParents=destino_id,
            removeParents=origem_id,
        )

    def excluir_pasta(self, pasta_id: str) -> None:
        """Remove a pasta do Google Drive.

        A pasta vai para a lixeira do Google, em vez de ser apagada de vez:
        o conteúdo dela fica recuperável por um tempo, e um engano na
        exclusão pode ser desfeito pelo próprio Drive.

        Args:
            pasta_id: Identificador da pasta do Google Drive.

        Raises:
            GDriveError: Quando o Google recusa a remoção.
        """
        servico = self._servico()
        try:
            servico.files().delete(fileId=pasta_id, supportsAllDrives=True).execute()
        except Exception as erro:  # noqa: BLE001 - a falha vira erro do conector
            raise _erro_do_google(
                erro,
                "Não foi possível remover a pasta do Google Drive. "
                "Verifique as permissões da conta e tente novamente.",
            ) from erro

    def _pai_atual(self, pasta_id: str) -> str | None:
        """Devolve a pasta que contém a pasta informada.

        Args:
            pasta_id: Identificador da pasta do Google Drive.

        Returns:
            O identificador da pasta que a contém, ou ``None`` quando ela
            está na raiz.

        Raises:
            GDriveError: Quando o Google recusa a consulta.
        """
        servico = self._servico()
        try:
            pasta = (
                servico.files()
                .get(fileId=pasta_id, fields="parents", supportsAllDrives=True)
                .execute()
            )
        except Exception as erro:  # noqa: BLE001 - a falha vira erro do conector
            raise _erro_do_google(
                erro,
                "Não foi possível consultar a pasta no Google Drive. "
                "Verifique as permissões da conta e tente novamente.",
            ) from erro

        pais = pasta.get("parents") or []
        return pais[0] if pais else None

    # ------------------------------------------------------------------
    # Arquivos
    # ------------------------------------------------------------------

    def listar_arquivos(self, pasta_id: str) -> list[DriveItem]:
        """Lista os arquivos de uma pasta, sem as subpastas.

        Args:
            pasta_id: Identificador da pasta a listar.

        Returns:
            Os arquivos da pasta, na ordem em que o Google devolve.

        Raises:
            GDriveError: Quando o Google recusa a listagem.
        """
        consulta = f"'{pasta_id}' in parents and mimeType != '{MIME_PASTA}' and trashed = false"

        return [
            item for item in self._listar(consulta, CAMPOS_DO_ITEM) if item.mime_type != MIME_PASTA
        ]

    def listar_subpastas(self, pasta_id: str) -> list[DriveItem]:
        """Lista as subpastas de uma pasta.

        Args:
            pasta_id: Identificador da pasta a listar.

        Returns:
            As subpastas da pasta.

        Raises:
            GDriveError: Quando o Google recusa a listagem.
        """
        consulta = f"'{pasta_id}' in parents and mimeType = '{MIME_PASTA}' and trashed = false"

        return [
            item for item in self._listar(consulta, CAMPOS_DO_ITEM) if item.mime_type == MIME_PASTA
        ]

    def listar_itens(self, pasta_id: str) -> list[DriveItem]:
        """Lista tudo o que está dentro de uma pasta: arquivos e subpastas.

        Args:
            pasta_id: Identificador da pasta a listar.

        Returns:
            Os itens da pasta, na ordem em que o Google devolve.

        Raises:
            GDriveError: Quando o Google recusa a listagem.
        """
        consulta = f"'{pasta_id}' in parents and trashed = false"

        return self._listar(consulta, CAMPOS_DO_ITEM)

    def buscar_por_nome(self, nome: str, pai_id: str | None = None) -> list[DriveItem]:
        """Busca os itens com o nome informado, dentro da pasta informada.

        A busca é **recursiva**: ela desce nas subpastas. É o que permite
        reencontrar um arquivo que o cliente soltou em uma pasta
        intermediária.

        Args:
            nome: Nome do item procurado.
            pai_id: Pasta onde a busca começa. Quando ausente, a busca começa
                na raiz configurada.

        Returns:
            Os itens encontrados.

        Raises:
            GDriveError: Quando o Google recusa a busca.
        """
        pai = pai_id if pai_id is not None else (self.root_folder_id or "root")
        consulta = f"'{pai}' in parents and name = '{_escapar(nome)}' and trashed = false"

        return self._listar(consulta, CAMPOS_DO_ITEM)

    def mover_arquivo(self, arquivo_id: str, destino_id: str, origem_id: str | None = None) -> None:
        """Move um arquivo de uma pasta para outra.

        Args:
            arquivo_id: Identificador do arquivo a mover.
            destino_id: Pasta de destino.
            origem_id: Pasta de origem, quando o arquivo precisa sair dela.

        Raises:
            GDriveError: Quando o Google recusa a movimentação.
        """
        self._atualizar_item(
            arquivo_id,
            {},
            addParents=destino_id,
            removeParents=origem_id,
        )

    def renomear_arquivo(self, arquivo_id: str, nome: str) -> None:
        """Muda o nome de um arquivo, sem trocar a pasta dele.

        Args:
            arquivo_id: Identificador do arquivo.
            nome: Novo nome do arquivo.

        Raises:
            GDriveError: Quando o Google recusa a renomeação.
        """
        self._atualizar_item(arquivo_id, {"name": nome})

    def renomear_e_mover(
        self,
        arquivo_id: str,
        nome: str,
        destino_id: str,
        origem_id: str | None = None,
    ) -> None:
        """Renomeia um arquivo e o move para outra pasta, na mesma chamada.

        Args:
            arquivo_id: Identificador do arquivo.
            nome: Novo nome do arquivo.
            destino_id: Pasta de destino.
            origem_id: Pasta de origem, quando o arquivo precisa sair dela.

        Raises:
            GDriveError: Quando o Google recusa a operação.
        """
        self._atualizar_item(
            arquivo_id,
            {"name": nome},
            addParents=destino_id,
            removeParents=origem_id,
        )

    def baixar_arquivo(self, arquivo_id: str) -> bytes:
        """Lê o conteúdo de um arquivo do Drive.

        Args:
            arquivo_id: Identificador do arquivo.

        Returns:
            O conteúdo bruto do arquivo.

        Raises:
            GDriveError: Quando o Google recusa a leitura.
        """
        servico = self._servico()
        try:
            conteudo = (
                servico.files().get_media(fileId=arquivo_id, supportsAllDrives=True).execute()
            )
        except Exception as erro:  # noqa: BLE001 - a falha vira erro do conector
            raise _erro_do_google(
                erro,
                "Não foi possível ler o arquivo do Google Drive. "
                "Verifique as permissões da conta e tente novamente.",
            ) from erro

        return _conteudo_da_resposta(conteudo)

    def baixar_texto(self, arquivo_id: str) -> str:
        """Lê o conteúdo de um arquivo como texto.

        Args:
            arquivo_id: Identificador do arquivo.

        Returns:
            O conteúdo do arquivo, decodificado em UTF-8.

        Raises:
            GDriveError: Quando o Google recusa a leitura.
        """
        return self.baixar_arquivo(arquivo_id).decode("utf-8")

    def baixar_json(self, arquivo_id: str) -> Any:
        """Lê o conteúdo de um arquivo como JSON.

        Args:
            arquivo_id: Identificador do arquivo.

        Returns:
            O conteúdo do arquivo, decodificado.

        Raises:
            GDriveError: Quando o Google recusa a leitura ou o conteúdo não é
                um JSON válido.
        """
        try:
            return json.loads(self.baixar_arquivo(arquivo_id).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as erro:
            raise GDriveError(
                f"O arquivo '{arquivo_id}' não tem um conteúdo JSON válido: {erro}"
            ) from erro

    def obter_arquivo(self, arquivo_id: str) -> DriveItem | None:
        """Consulta um arquivo do Drive pelo identificador.

        Args:
            arquivo_id: Identificador do arquivo.

        Returns:
            O arquivo encontrado, ou ``None`` quando ele não existe mais.

        Raises:
            GDriveError: Quando o Google recusa a consulta.
        """
        servico = self._servico()
        try:
            arquivo = (
                servico.files()
                .get(
                    fileId=arquivo_id,
                    fields=CAMPOS_DO_ITEM,
                    supportsAllDrives=True,
                )
                .execute()
            )
        except Exception as erro:  # noqa: BLE001 - a falha vira erro do conector
            if _status_do_erro(erro) == 404:
                return None
            raise _erro_do_google(
                erro,
                "Não foi possível consultar o arquivo no Google Drive. "
                "Verifique as permissões da conta e tente novamente.",
            ) from erro

        if not arquivo:
            return None

        return _item_de(arquivo, arquivo_id)

    def enviar_arquivo(self, nome: str, conteudo: bytes, pasta_id: str) -> str:
        """Grava um arquivo em uma pasta do Drive.

        Args:
            nome: Nome do arquivo a criar.
            conteudo: Conteúdo do arquivo.
            pasta_id: Pasta onde o arquivo é gravado.

        Returns:
            O identificador do arquivo criado.

        Raises:
            GDriveError: Quando o Google recusa a gravação.
        """
        servico = self._servico()
        corpo: dict[str, Any] = {"name": nome, "parents": [pasta_id]}

        try:
            from googleapiclient.http import MediaIoBaseUpload
        except ImportError as erro:  # pragma: no cover - dependência declarada
            raise ConfigurationError(
                "A biblioteca do Google não está instalada. "
                "Instale as dependências do pacote (google-api-python-client)."
            ) from erro

        try:
            arquivo = (
                servico.files()
                .create(
                    body=corpo,
                    media_body=MediaIoBaseUpload(
                        io.BytesIO(conteudo),
                        mimetype=_mimetype_do_arquivo(nome),
                        resumable=False,
                    ),
                    fields="id",
                )
                .execute()
            )
        except Exception as erro:  # noqa: BLE001 - a falha vira erro do conector
            raise _erro_do_google(
                erro,
                "Não foi possível gravar o arquivo no Google Drive. "
                "Verifique as permissões da conta e tente novamente.",
            ) from erro

        return str(arquivo.get("id", ""))

    # ------------------------------------------------------------------
    # Internos
    # ------------------------------------------------------------------

    def _listar(self, consulta: str, campos: str) -> list[DriveItem]:
        """Percorre as páginas do Drive e devolve os itens da consulta.

        A listagem do Drive é paginada: a busca pelo nome de um item precisa
        ver a conta inteira, e a conta tem mais itens do que uma página.

        Args:
            consulta: Consulta no formato do Drive.
            campos: Campos pedidos ao Drive.

        Returns:
            Os itens, na ordem em que o Google devolve.

        Raises:
            GDriveError: Quando o Google recusa a listagem.
        """
        servico = self._servico()

        itens: list[DriveItem] = []
        token: str | None = None
        try:
            while True:
                resposta = (
                    servico.files()
                    .list(
                        q=consulta,
                        fields=f"nextPageToken,files({campos})",
                        pageSize=1000,
                        pageToken=token,
                        supportsAllDrives=True,
                        includeItemsFromAllDrives=True,
                    )
                    .execute()
                )
                itens.extend(_item_de(bruto) for bruto in resposta.get("files", []))
                token = resposta.get("nextPageToken")
                if not token:
                    break
        except Exception as erro:  # noqa: BLE001 - a falha vira erro do conector
            raise _erro_do_google(
                erro,
                "Não foi possível listar o Google Drive. "
                "Verifique as permissões da conta e tente novamente.",
            ) from erro

        return itens

    def _atualizar_item(
        self,
        item_id: str,
        corpo: dict[str, Any],
        **consulta: str | None,
    ) -> None:
        """Atualiza os dados de um item do Drive.

        Args:
            item_id: Identificador do item.
            corpo: Campos do item que mudam, como o nome.
            consulta: Parâmetros da consulta, como as pastas da movimentação.

        Raises:
            GDriveError: Quando o Google recusa a atualização.
        """
        servico = self._servico()
        parametros = {nome: valor for nome, valor in consulta.items() if valor is not None}
        try:
            servico.files().update(
                fileId=item_id,
                body=corpo,
                supportsAllDrives=True,
                **parametros,
            ).execute()
        except Exception as erro:  # noqa: BLE001 - a falha vira erro do conector
            raise _erro_do_google(
                erro,
                "Não foi possível atualizar o item no Google Drive. "
                "Verifique as permissões da conta e tente novamente.",
            ) from erro


def _escapar(texto: str) -> str:
    """Escapa o texto para a consulta do Drive.

    A consulta é montada por texto, e aspas dentro do nome quebrariam a
    consulta. A aspa simples é escapada, e a barra invertida também.

    Args:
        texto: Texto a escapar.

    Returns:
        O texto escapado.
    """
    return texto.replace("\\", "\\\\").replace("'", "\\'")


def _status_do_erro(erro: Exception) -> int | None:
    """Devolve o código HTTP do erro devolvido pelo Google.

    Args:
        erro: A exceção levantada pela biblioteca do Google.

    Returns:
        O código HTTP do erro, ou ``None`` quando ele não é conhecido.
    """
    resposta = getattr(erro, "resp", None)
    status = getattr(resposta, "status", None)
    return status if isinstance(status, int) else None


def _erro_do_google(erro: Exception, mensagem: str) -> GDriveError:
    """Traduz o erro do Google no erro do conector.

    O código HTTP diz o que aconteceu: `401` é falta de autorização, `403` é
    permissão negada, `404` é item que não existe, e `429` é limite de taxa.

    Args:
        erro: A exceção levantada pela biblioteca do Google.
        mensagem: A mensagem que o consumidor lê.

    Returns:
        O erro do conector, correspondente ao que o Google respondeu.
    """
    status = _status_do_erro(erro)

    if status == 401:
        return AuthenticationError(mensagem)
    if status == 403:
        return PermissionDeniedError(mensagem)
    if status == 404:
        return NotFoundError(mensagem)
    if status == 429:
        return TransientError(mensagem)
    return GDriveError(mensagem)


def _escopos_do_ambiente() -> list[str]:
    """Os escopos pedidos ao Google, lidos do ambiente.

    Returns:
        Os escopos da variável de ambiente, ou o escopo mínimo.
    """
    bruto = os.environ.get(ENV_ESCOPOS, "").strip()
    if not bruto:
        return [ESCOPO_PADRAO]
    return [escopo.strip() for escopo in bruto.split(",") if escopo.strip()]


def _conteudo_da_resposta(resposta: Any) -> bytes:
    """Extrai os bytes da resposta de download do Drive.

    A biblioteca devolve o conteúdo direto, ou um objeto com `read()`, a
    depender da versão. Os dois caminhos são tratados aqui.
    """
    if isinstance(resposta, bytes):
        return resposta
    if hasattr(resposta, "read"):
        return bytes(resposta.read())
    if isinstance(resposta, str):
        return resposta.encode("utf-8")
    return bytes(resposta)


def _item_de(bruto: dict[str, Any], identificador: str = "") -> DriveItem:
    """Monta o item do Drive a partir do que o Google devolveu.

    Args:
        bruto: O item como veio na resposta do Google.
        identificador: Identificador usado quando o Google não o devolve.

    Returns:
        O item do Drive.
    """
    pais = bruto.get("parents") or []
    mime = bruto.get("mimeType", "")

    return DriveItem(
        id=bruto.get("id", identificador),
        name=bruto.get("name", ""),
        mime_type=mime,
        size=int(bruto["size"]) if bruto.get("size") else None,
        md5_checksum=bruto.get("md5Checksum", ""),
        modified_time=bruto.get("modifiedTime", ""),
        web_url=bruto.get("webViewLink", ""),
        parents=tuple(pais),
        trashed=bool(bruto.get("trashed", False)),
    )
