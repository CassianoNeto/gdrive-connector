"""Contrato do cliente de Drive e os modelos do Drive.

O contrato é a porta de entrada do pacote: qualquer implementação dele serve
ao projeto consumidor — a que fala com o Google, a que funciona em memória,
ou a que um teste escreve à mão.

Os modelos são **neutros**: eles descrevem o que o Drive devolve (identificador,
nome, tipo, tamanho, checksum, data de alteração, endereço) e nada mais. A
regra de negócio de quem os usa — como a pasta de um cliente se chama, o que
significa cada competência — fica no projeto consumidor.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class DriveFolder:
    """Uma pasta do Google Drive.

    Attributes:
        id: Identificador da pasta.
        name: Nome da pasta.
        web_url: Endereço da pasta no navegador.
    """

    id: str
    name: str
    web_url: str = ""


@dataclass(frozen=True)
class DriveItem:
    """Um arquivo (ou uma pasta) do Google Drive.

    Attributes:
        id: Identificador do item.
        name: Nome do item.
        mime_type: Tipo do item, como o Google informa.
        size: Tamanho do arquivo em bytes, quando o Google informa.
        md5_checksum: Checksum MD5 do conteúdo, quando o Google informa.
        modified_time: Data da última alteração, em ISO 8601.
        web_url: Endereço do item no navegador.
        parents: Identificadores das pastas que contêm o item.
        trashed: Indica que o item está na lixeira.
    """

    id: str
    name: str
    mime_type: str = ""
    size: int | None = None
    md5_checksum: str = ""
    modified_time: str = ""
    web_url: str = ""
    parents: tuple[str, ...] = field(default_factory=tuple)
    trashed: bool = False


class ClienteDrive(ABC):
    """Contrato de um cliente de Google Drive.

    O contrato cobre a criação e a remoção de pastas, a listagem, a
    movimentação e a renomeação de arquivos, a leitura de conteúdo e de
    metadados, a escrita de arquivos e a autorização do usuário.
    """

    @abstractmethod
    def criar_pasta(self, nome: str, pai_id: str | None = None) -> DriveFolder:
        """Cria uma pasta e devolve o identificador e o endereço.

        Args:
            nome: Nome da pasta a criar.
            pai_id: Pasta onde a nova pasta nasce. Quando ausente, a pasta é
                criada na raiz configurada.
        """

    @abstractmethod
    def obter_pasta(self, pasta_id: str) -> DriveFolder | None:
        """Consulta uma pasta pelo identificador.

        Args:
            pasta_id: Identificador da pasta no Google Drive.

        Returns:
            A pasta encontrada, ou ``None`` quando o identificador não
            corresponde a nenhuma pasta ativa.
        """

    @abstractmethod
    def listar_pastas(self, pai_id: str | None = None) -> list[DriveFolder]:
        """Lista as pastas ativas que são filhas diretas da pasta informada.

        Args:
            pai_id: Pasta onde as pastas são procuradas. Quando ausente, a
                listagem é feita na raiz configurada.
        """

    @abstractmethod
    def listar_arquivos(self, pasta_id: str) -> list[DriveItem]:
        """Lista os arquivos de uma pasta, sem as subpastas.

        Args:
            pasta_id: Identificador da pasta a listar.
        """

    @abstractmethod
    def listar_subpastas(self, pasta_id: str) -> list[DriveItem]:
        """Lista as subpastas de uma pasta.

        Args:
            pasta_id: Identificador da pasta a listar.
        """

    @abstractmethod
    def listar_itens(self, pasta_id: str) -> list[DriveItem]:
        """Lista tudo o que está dentro de uma pasta: arquivos e subpastas.

        Args:
            pasta_id: Identificador da pasta a listar.
        """

    @abstractmethod
    def buscar_por_nome(self, nome: str, pai_id: str | None = None) -> list[DriveItem]:
        """Busca os itens com o nome informado, dentro da pasta informada.

        A busca é **recursiva**: ela desce nas subpastas. É o que permite
        reencontrar um arquivo que o cliente soltou em uma pasta intermediária.

        Args:
            nome: Nome do item procurado.
            pai_id: Pasta onde a busca começa. Quando ausente, a busca começa
                na raiz configurada.
        """

    @abstractmethod
    def renomear_pasta(self, pasta_id: str, nome: str) -> None:
        """Muda o nome de uma pasta, sem trocar a pasta dela.

        Args:
            pasta_id: Identificador da pasta.
            nome: Novo nome da pasta.
        """

    @abstractmethod
    def mover_pasta(self, pasta_id: str, destino_id: str, origem_id: str | None = None) -> None:
        """Move uma pasta para outra.

        Args:
            pasta_id: Identificador da pasta a mover.
            destino_id: Pasta de destino.
            origem_id: Pasta de origem, quando a pasta precisa sair dela.
                Quando ausente, a pasta sai de onde estiver.
        """

    @abstractmethod
    def excluir_pasta(self, pasta_id: str) -> None:
        """Remove a pasta do Drive.

        A pasta vai para a lixeira, em vez de ser apagada de vez: o conteúdo
        dela fica recuperável por um tempo.

        Args:
            pasta_id: Identificador da pasta a remover.
        """

    @abstractmethod
    def mover_arquivo(self, arquivo_id: str, destino_id: str, origem_id: str | None = None) -> None:
        """Move um arquivo de uma pasta para outra.

        Args:
            arquivo_id: Identificador do arquivo a mover.
            destino_id: Pasta de destino.
            origem_id: Pasta de origem, quando o arquivo precisa sair dela.
        """

    @abstractmethod
    def renomear_arquivo(self, arquivo_id: str, nome: str) -> None:
        """Muda o nome de um arquivo, sem trocar a pasta dele.

        Args:
            arquivo_id: Identificador do arquivo.
            nome: Novo nome do arquivo.
        """

    @abstractmethod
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
        """

    @abstractmethod
    def baixar_arquivo(self, arquivo_id: str) -> bytes:
        """Lê o conteúdo de um arquivo.

        Args:
            arquivo_id: Identificador do arquivo.
        """

    @abstractmethod
    def baixar_texto(self, arquivo_id: str) -> str:
        """Lê o conteúdo de um arquivo como texto.

        Args:
            arquivo_id: Identificador do arquivo.
        """

    @abstractmethod
    def baixar_json(self, arquivo_id: str) -> Any:
        """Lê o conteúdo de um arquivo como JSON.

        Args:
            arquivo_id: Identificador do arquivo.
        """

    @abstractmethod
    def obter_arquivo(self, arquivo_id: str) -> DriveItem | None:
        """Consulta um arquivo pelo identificador.

        Args:
            arquivo_id: Identificador do arquivo.

        Returns:
            O arquivo encontrado, ou ``None`` quando ele não existe mais.
        """

    @abstractmethod
    def enviar_arquivo(self, nome: str, conteudo: bytes, pasta_id: str) -> str:
        """Grava um arquivo em uma pasta do Drive.

        Args:
            nome: Nome do arquivo a criar.
            conteudo: Conteúdo do arquivo.
            pasta_id: Pasta onde o arquivo é gravado.

        Returns:
            O identificador do arquivo criado.
        """

    @abstractmethod
    def autorizar(self) -> None:
        """Executa o fluxo de autorização e grava o token em disco."""

    @property
    @abstractmethod
    def autorizado(self) -> bool:
        """Indica se o cliente já tem autorização válida."""
