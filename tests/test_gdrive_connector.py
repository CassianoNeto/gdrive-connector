"""Testes do conector do Google Drive.

Os testes não tocam na rede: o cliente em memória cobre o contrato inteiro, e
o cliente do Google é testado com um serviço falso, que devolve páginas e
erros como o Google devolveria.
"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from gdrive_connector import (
    AuthenticationError,
    ClienteDrive,
    ConfigurationError,
    DriveFolder,
    DriveItem,
    GDriveError,
    GoogleDriveClient,
    MemoryDriveClient,
    NotFoundError,
    PermissionDeniedError,
    TransientError,
)
from gdrive_connector.google_drive import ESCOPO_PADRAO, state_confere

# ----------------------------------------------------------------------
# O contrato
# ----------------------------------------------------------------------


def test_o_contrato_cobre_as_operacoes_de_pasta_e_de_arquivo() -> None:
    """O contrato tem as operações de pasta, de arquivo e de autorização."""
    esperadas = {
        "autorizar",
        "autorizado",
        "baixar_arquivo",
        "baixar_json",
        "baixar_texto",
        "buscar_por_nome",
        "criar_pasta",
        "enviar_arquivo",
        "excluir_pasta",
        "listar_arquivos",
        "listar_itens",
        "listar_pastas",
        "listar_subpastas",
        "mover_arquivo",
        "mover_pasta",
        "obter_arquivo",
        "obter_pasta",
        "renomear_arquivo",
        "renomear_e_mover",
        "renomear_pasta",
    }

    assert esperadas <= set(ClienteDrive.__abstractmethods__)


def test_os_dois_clientes_implementam_o_contrato() -> None:
    """O cliente do Google e o cliente em memória implementam o contrato."""
    assert not GoogleDriveClient.__abstractmethods__
    assert not MemoryDriveClient.__abstractmethods__


# ----------------------------------------------------------------------
# O cliente em memória
# ----------------------------------------------------------------------


@pytest.fixture
def cliente() -> MemoryDriveClient:
    """Devolve um cliente em memória autorizado."""
    cliente = MemoryDriveClient()
    cliente.autorizar()
    return cliente


def test_o_cliente_em_memoria_cria_e_lista_a_pasta(cliente: MemoryDriveClient) -> None:
    """A pasta criada aparece na listagem da pasta raiz."""
    pasta = cliente.criar_pasta("Relatorios")

    assert isinstance(pasta, DriveFolder)
    assert pasta.name == "Relatorios"
    assert [item.name for item in cliente.listar_pastas()] == ["Relatorios"]


def test_o_cliente_em_memoria_consulta_a_pasta(cliente: MemoryDriveClient) -> None:
    """A pasta é consultada pelo identificador."""
    pasta = cliente.criar_pasta("Relatorios")

    assert cliente.obter_pasta(pasta.id).name == "Relatorios"
    assert cliente.obter_pasta("inexistente") is None


def test_o_cliente_em_memoria_grava_e_le_o_arquivo(cliente: MemoryDriveClient) -> None:
    """O arquivo gravado é lido byte a byte."""
    pasta = cliente.criar_pasta("Relatorios")

    identificador = cliente.enviar_arquivo("relatorio.json", b'{"a": 1}', pasta.id)

    assert cliente.baixar_arquivo(identificador) == b'{"a": 1}'
    assert cliente.baixar_texto(identificador) == '{"a": 1}'
    assert cliente.baixar_json(identificador) == {"a": 1}


def test_o_cliente_em_memoria_le_o_json_invalido(cliente: MemoryDriveClient) -> None:
    """Um conteúdo que não é JSON é recusado."""
    pasta = cliente.criar_pasta("Relatorios")
    identificador = cliente.enviar_arquivo("relatorio.json", b"nao e json", pasta.id)

    with pytest.raises(GDriveError):
        cliente.baixar_json(identificador)


def test_o_cliente_em_memoria_le_os_metadados(cliente: MemoryDriveClient) -> None:
    """O item traz identificador, nome, tipo, tamanho, checksum e data."""
    pasta = cliente.criar_pasta("Relatorios")
    identificador = cliente.enviar_arquivo("relatorio.json", b'{"a": 1}', pasta.id)

    item = cliente.obter_arquivo(identificador)

    assert isinstance(item, DriveItem)
    assert item.id == identificador
    assert item.name == "relatorio.json"
    assert item.mime_type == "application/json"
    assert item.size == 8
    assert item.md5_checksum == hashlib.md5(b'{"a": 1}').hexdigest()
    assert item.modified_time
    assert item.parents == (pasta.id,)


def test_o_cliente_em_memoria_renomeia_e_move(cliente: MemoryDriveClient) -> None:
    """O item é renomeado e movido, e a mudança é visível."""
    origem = cliente.criar_pasta("Relatorios")
    destino = cliente.criar_pasta("Processados")
    identificador = cliente.enviar_arquivo("bruto.txt", b"conteudo", origem.id)

    cliente.renomear_e_mover(identificador, "tratado.txt", destino.id)

    assert cliente.obter_arquivo(identificador).name == "tratado.txt"
    assert cliente.listar_arquivos(origem.id) == []
    assert [item.name for item in cliente.listar_arquivos(destino.id)] == ["tratado.txt"]


def test_o_cliente_em_memoria_busca_por_nome(cliente: MemoryDriveClient) -> None:
    """A busca desce nas subpastas e acha o arquivo pelo nome."""
    pasta = cliente.criar_pasta("Relatorios")
    subpasta = cliente.criar_pasta("2025-01", pai_id=pasta.id)
    cliente.enviar_arquivo("declaracao.TXT", b"conteudo", subpasta.id)

    achados = cliente.buscar_por_nome("declaracao.TXT")

    assert [item.name for item in achados] == ["declaracao.TXT"]


def test_o_cliente_em_memoria_manda_a_pasta_para_a_lixeira(cliente: MemoryDriveClient) -> None:
    """A pasta excluída some da listagem."""
    pasta = cliente.criar_pasta("Relatorios")

    cliente.excluir_pasta(pasta.id)

    assert cliente.obter_pasta(pasta.id) is None
    assert cliente.listar_pastas() == []


def test_o_cliente_em_memoria_recusa_a_pasta_que_nao_existe(cliente: MemoryDriveClient) -> None:
    """A pasta inexistente é recusada com erro de não encontrado."""
    with pytest.raises(NotFoundError):
        cliente.listar_arquivos("inexistente")


# ----------------------------------------------------------------------
# O cliente do Google
# ----------------------------------------------------------------------


class _Chamada:
    """Uma chamada do serviço do Google, que devolve o resultado ou o erro."""

    def __init__(self, resultado=None, erro: Exception | None = None) -> None:
        self.resultado = resultado
        self.erro = erro

    def execute(self):
        """Executa a chamada."""
        if self.erro is not None:
            raise self.erro
        return self.resultado


class _ServicoFalso:
    """Serviço do Google falso: devolve páginas e erros sob comando."""

    def __init__(
        self,
        paginas: list[dict] | None = None,
        erro: Exception | None = None,
        item: dict | None = None,
    ) -> None:
        self.paginas = paginas or [{"files": []}]
        self.erro = erro
        self.item = item or {}
        self.chamadas: list[tuple[str, dict]] = []

    def files(self):
        """Devolve o próprio serviço, como a biblioteca faz."""
        return self

    def list(self, **consulta):
        """Devolve a página pedida."""
        self.chamadas.append(("list", consulta))
        if self.erro is not None:
            return _Chamada(erro=self.erro)
        indice = 0 if not consulta.get("pageToken") else int(consulta["pageToken"])
        return _Chamada(resultado=self.paginas[indice])

    def get(self, **consulta):
        """Devolve o item pedido."""
        self.chamadas.append(("get", consulta))
        if self.erro is not None:
            return _Chamada(erro=self.erro)
        return _Chamada(resultado=self.item)

    def create(self, **consulta):
        """Devolve o item criado."""
        self.chamadas.append(("create", consulta))
        if self.erro is not None:
            return _Chamada(erro=self.erro)
        return _Chamada(resultado={"id": "criado-1", "name": "Relatorios"})

    def update(self, **consulta):
        """Devolve o item atualizado."""
        self.chamadas.append(("update", consulta))
        if self.erro is not None:
            return _Chamada(erro=self.erro)
        return _Chamada(resultado={})

    def delete(self, **consulta):
        """Devolve o item removido."""
        self.chamadas.append(("delete", consulta))
        if self.erro is not None:
            return _Chamada(erro=self.erro)
        return _Chamada(resultado={})

    def get_media(self, **consulta):
        """Devolve o conteúdo do arquivo."""
        self.chamadas.append(("get_media", consulta))
        if self.erro is not None:
            return _Chamada(erro=self.erro)
        return _Chamada(resultado=b"conteudo")


def _erro_do_google(status: int) -> Exception:
    """Devolve um erro como o que a biblioteca do Google levanta."""
    erro = Exception(f"erro {status}")
    erro.resp = SimpleNamespace(status=status)  # type: ignore[attr-defined]
    return erro


def _cliente_com_servico(servico: _ServicoFalso, tmp_path) -> GoogleDriveClient:
    """Devolve um cliente do Google apontado para o serviço falso."""
    cliente = GoogleDriveClient(
        credentials_path=tmp_path / "client_secret.json",
        token_path=tmp_path / "token.json",
        scopes=["https://www.googleapis.com/auth/drive.readonly"],
    )
    cliente._servico = lambda: servico  # type: ignore[method-assign]
    return cliente


def test_o_cliente_do_google_percorre_todas_as_paginas(tmp_path) -> None:
    """A listagem percorre as páginas até o fim."""
    servico = _ServicoFalso(
        paginas=[
            {
                "nextPageToken": "1",
                "files": [{"id": "a", "name": "primeiro", "mimeType": "application/json"}],
            },
            {"files": [{"id": "b", "name": "segundo", "mimeType": "application/json"}]},
        ]
    )
    cliente = _cliente_com_servico(servico, tmp_path)

    itens = cliente.listar_itens("pasta-1")

    assert [item.name for item in itens] == ["primeiro", "segundo"]
    assert len(servico.chamadas) == 2
    assert servico.chamadas[1][1]["pageToken"] == "1"


def test_o_cliente_do_google_devolve_a_pasta_criada(tmp_path) -> None:
    """A pasta criada volta com o identificador e o nome."""
    servico = _ServicoFalso()
    cliente = _cliente_com_servico(servico, tmp_path)

    pasta = cliente.criar_pasta("Relatorios")

    assert pasta.id == "criado-1"
    assert pasta.name == "Relatorios"


def test_o_cliente_do_google_devolve_os_metadados_do_arquivo(tmp_path) -> None:
    """O item traz o checksum e a data de alteração que o Google devolveu."""
    servico = _ServicoFalso(
        item={
            "id": "arquivo-1",
            "name": "relatorio.json",
            "mimeType": "application/json",
            "size": "42",
            "md5Checksum": "abc123",
            "modifiedTime": "2025-01-31T10:00:00.000Z",
            "parents": ["pasta-1"],
        }
    )
    cliente = _cliente_com_servico(servico, tmp_path)

    item = cliente.obter_arquivo("arquivo-1")

    assert item is not None
    assert item.md5_checksum == "abc123"
    assert item.modified_time == "2025-01-31T10:00:00.000Z"
    assert item.parents == ("pasta-1",)


def test_o_cliente_do_google_traduz_o_erro_do_google(tmp_path) -> None:
    """O código HTTP do Google decide a exceção do conector."""
    casos = [
        (401, AuthenticationError),
        (403, PermissionDeniedError),
        (404, NotFoundError),
        (429, TransientError),
        (500, GDriveError),
    ]

    for status, esperado in casos:
        cliente = _cliente_com_servico(_ServicoFalso(erro=_erro_do_google(status)), tmp_path)

        with pytest.raises(esperado):
            cliente.listar_itens("pasta-1")


def test_o_cliente_do_google_devolve_none_para_a_pasta_inexistente(tmp_path) -> None:
    """A pasta que o Google não devolve é ``None``, e não uma falha."""
    servico = _ServicoFalso(erro=_erro_do_google(404))
    cliente = _cliente_com_servico(servico, tmp_path)

    assert cliente.obter_pasta("pasta-1") is None


def test_o_cliente_do_google_escapa_o_nome_na_consulta(tmp_path) -> None:
    """O nome com aspas simples não quebra a consulta do Drive."""
    servico = _ServicoFalso()
    cliente = _cliente_com_servico(servico, tmp_path)

    cliente.buscar_por_nome("arquivo's.txt")

    consulta = servico.chamadas[0][1]["q"]
    assert "arquivo\\'s.txt" in consulta


# ----------------------------------------------------------------------
# A configuração e a autorização
# ----------------------------------------------------------------------


def test_a_configuracao_vem_do_ambiente(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sem configuração explícita, o cliente lê o ambiente."""
    monkeypatch.setenv("GDRIVE_CREDENTIALS_PATH", str(tmp_path / "credenciais.json"))
    monkeypatch.setenv("GDRIVE_TOKEN_PATH", str(tmp_path / "token.json"))
    monkeypatch.setenv("GDRIVE_SCOPES", "https://www.googleapis.com/auth/drive.readonly")
    monkeypatch.setenv("GDRIVE_ROOT_FOLDER_ID", "pasta-raiz")

    cliente = GoogleDriveClient()

    assert cliente.credentials_path == tmp_path / "credenciais.json"
    assert cliente.token_path == tmp_path / "token.json"
    assert cliente.scopes == ["https://www.googleapis.com/auth/drive.readonly"]
    assert cliente.root_folder_id == "pasta-raiz"


def test_a_configuracao_explicita_tem_a_precedencia(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A configuração dada na construção vale mais que a do ambiente."""
    monkeypatch.setenv("GDRIVE_TOKEN_PATH", str(tmp_path / "do-ambiente.json"))

    cliente = GoogleDriveClient(token_path=tmp_path / "explicito.json")

    assert cliente.token_path == tmp_path / "explicito.json"


def test_o_escopo_padrao_alcanca_so_o_que_o_conector_criou(tmp_path) -> None:
    """Sem escopo informado, o escopo mínimo é o padrão."""
    cliente = GoogleDriveClient(
        credentials_path=tmp_path / "credenciais.json",
        token_path=tmp_path / "token.json",
    )

    assert cliente.scopes == [ESCOPO_PADRAO]


def test_o_cliente_recusa_a_uri_de_redirecionamento_fora_da_maquina(tmp_path) -> None:
    """A URI de redirecionamento precisa apontar para a própria máquina."""
    cliente = GoogleDriveClient(
        credentials_path=tmp_path / "credenciais.json",
        token_path=tmp_path / "token.json",
        redirect_uri="https://exemplo.com/callback",
    )

    with pytest.raises(ConfigurationError):
        cliente.autorizar()


def test_o_cliente_recusa_o_arquivo_de_credenciais_ausente(tmp_path) -> None:
    """O arquivo de credenciais que falta é um erro de configuração."""
    cliente = GoogleDriveClient(
        credentials_path=tmp_path / "ausente.json",
        token_path=tmp_path / "token.json",
    )

    with pytest.raises(ConfigurationError):
        cliente.autorizar()


def test_o_cliente_diz_se_esta_autorizado(tmp_path) -> None:
    """O cliente só está autorizado com um token renovável em disco."""
    cliente = GoogleDriveClient(
        credentials_path=tmp_path / "credenciais.json",
        token_path=tmp_path / "token.json",
    )

    assert cliente.autorizado is False

    cliente.token_path.write_text(json.dumps({"refresh_token": "renovacao"}), encoding="utf-8")

    assert cliente.autorizado is True


def test_o_token_sem_renovacao_nao_autoriza(tmp_path) -> None:
    """Um token sem chave de renovação não autoriza o cliente."""
    cliente = GoogleDriveClient(
        credentials_path=tmp_path / "credenciais.json",
        token_path=tmp_path / "token.json",
    )
    cliente.token_path.write_text(json.dumps({"token": "acesso"}), encoding="utf-8")

    assert cliente.autorizado is False


# ----------------------------------------------------------------------
# A segurança do fluxo de autorização
# ----------------------------------------------------------------------


def test_o_state_conferente_e_aceito() -> None:
    """O `state` que confere é aceito."""
    assert state_confere("abc", "abc") is True


def test_o_state_diferente_e_recusado() -> None:
    """Um `state` devolvido por outro site é recusado."""
    assert state_confere("abc", "xyz") is False


def test_o_state_ausente_e_recusado() -> None:
    """Sem `state` gerado, nada é aceito."""
    assert state_confere(None, "abc") is False
    assert state_confere("abc", None) is False
