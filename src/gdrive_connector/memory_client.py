"""Cliente de Drive em memória, para testes.

O cliente em memória implementa o mesmo contrato do cliente do Google, sem
rede e sem credencial: ele guarda as pastas e os arquivos num dicionário da
própria máquina. É ele que permite ao projeto consumidor testar as regras de
negócio — a pasta do cliente, o arquivo da competência, o recibo de leitura —
sem depender do Google.

A pasta raiz é virtual: ela existe desde o começo, e é onde nascem as pastas
criadas sem pai informado.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from gdrive_connector.base import ClienteDrive, DriveFolder, DriveItem
from gdrive_connector.exceptions import GDriveError, NotFoundError


@dataclass
class _Item:
    """Um item guardado em memória: uma pasta ou um arquivo."""

    id: str
    nome: str
    mime_type: str
    pai: str | None = None
    conteudo: bytes = b""
    lixeira: bool = False
    modificado_em: str = ""


@dataclass
class _Estado:
    """O estado do Drive em memória."""

    itens: dict[str, _Item] = field(default_factory=dict)
    contador: int = 0


class MemoryDriveClient(ClienteDrive):
    """Cliente de Drive que funciona em memória.

    Ele serve ao teste: o mesmo contrato, as mesmas respostas e as mesmas
    exceções do cliente real, sem rede.
    """

    #: MIME type de uma pasta.
    MIME_PASTA = "application/vnd.google-apps.folder"

    def __init__(self, root_folder_id: str = "root") -> None:
        """Monta o cliente.

        Args:
            root_folder_id: Identificador da pasta raiz virtual.
        """
        self.root_folder_id = root_folder_id
        self.estado = _Estado()
        self.estado.itens[root_folder_id] = _Item(
            id=root_folder_id,
            nome="Meu Drive",
            mime_type=self.MIME_PASTA,
            pai=None,
        )
        self._autorizado = False

    # ------------------------------------------------------------------
    # Autorização
    # ------------------------------------------------------------------

    @property
    def autorizado(self) -> bool:
        """Indica que o cliente está pronto para uso."""
        return self._autorizado

    def autorizar(self) -> None:
        """Autoriza o cliente: em memória, não há fluxo nenhum."""
        self._autorizado = True

    # ------------------------------------------------------------------
    # Pastas
    # ------------------------------------------------------------------

    def criar_pasta(self, nome: str, pai_id: str | None = None) -> DriveFolder:
        """Cria uma pasta em memória."""
        pai = pai_id or self.root_folder_id
        self._exigir_pasta(pai)

        item = self._novo_item(nome, self.MIME_PASTA, pai)
        return DriveFolder(id=item.id, name=item.nome, web_url=f"mem://pasta/{item.id}")

    def obter_pasta(self, pasta_id: str) -> DriveFolder | None:
        """Consulta uma pasta em memória."""
        item = self.estado.itens.get(pasta_id)
        if item is None or item.lixeira or item.mime_type != self.MIME_PASTA:
            return None
        return DriveFolder(id=item.id, name=item.nome, web_url=f"mem://pasta/{item.id}")

    def listar_pastas(self, pai_id: str | None = None) -> list[DriveFolder]:
        """Lista as pastas filhas diretas da pasta informada."""
        pai = pai_id or self.root_folder_id
        return [
            DriveFolder(id=item.id, name=item.name, web_url=f"mem://pasta/{item.id}")
            for item in self._filhos(pai)
            if item.mime_type == self.MIME_PASTA
        ]

    def renomear_pasta(self, pasta_id: str, nome: str) -> None:
        """Muda o nome de uma pasta."""
        self._renomear(pasta_id, nome)

    def mover_pasta(self, pasta_id: str, destino_id: str, origem_id: str | None = None) -> None:
        """Move uma pasta para outra."""
        self._mover(pasta_id, destino_id)

    def excluir_pasta(self, pasta_id: str) -> None:
        """Manda a pasta para a lixeira."""
        item = self.estado.itens.get(pasta_id)
        if item is None:
            raise NotFoundError(f"A pasta '{pasta_id}' não existe no Drive.")
        item.lixeira = True

    # ------------------------------------------------------------------
    # Arquivos
    # ------------------------------------------------------------------

    def listar_arquivos(self, pasta_id: str) -> list[DriveItem]:
        """Lista os arquivos da pasta, sem as subpastas."""
        return [item for item in self._filhos(pasta_id) if item.mime_type != self.MIME_PASTA]

    def listar_subpastas(self, pasta_id: str) -> list[DriveItem]:
        """Lista as subpastas da pasta."""
        return [item for item in self._filhos(pasta_id) if item.mime_type == self.MIME_PASTA]

    def listar_itens(self, pasta_id: str) -> list[DriveItem]:
        """Lista tudo o que está dentro da pasta."""
        return self._filhos(pasta_id)

    def buscar_por_nome(self, nome: str, pai_id: str | None = None) -> list[DriveItem]:
        """Busca, recursivamente, os itens com o nome informado."""
        raiz = pai_id or self.root_folder_id
        achados: list[DriveItem] = []
        self._buscar(raiz, nome, achados)
        return achados

    def mover_arquivo(self, arquivo_id: str, destino_id: str, origem_id: str | None = None) -> None:
        """Move um arquivo para outra pasta."""
        self._mover(arquivo_id, destino_id)

    def renomear_arquivo(self, arquivo_id: str, nome: str) -> None:
        """Muda o nome de um arquivo."""
        self._renomear(arquivo_id, nome)

    def renomear_e_mover(
        self,
        arquivo_id: str,
        nome: str,
        destino_id: str,
        origem_id: str | None = None,
    ) -> None:
        """Renomeia um arquivo e o move para outra pasta."""
        self._renomear(arquivo_id, nome)
        self._mover(arquivo_id, destino_id)

    def baixar_arquivo(self, arquivo_id: str) -> bytes:
        """Lê o conteúdo de um arquivo."""
        item = self.estado.itens.get(arquivo_id)
        if item is None or item.lixeira:
            raise NotFoundError(f"O arquivo '{arquivo_id}' não existe no Drive.")
        return item.conteudo

    def baixar_texto(self, arquivo_id: str) -> str:
        """Lê o conteúdo de um arquivo como texto."""
        return self.baixar_arquivo(arquivo_id).decode("utf-8")

    def baixar_json(self, arquivo_id: str) -> Any:
        """Lê o conteúdo de um arquivo como JSON."""
        try:
            return json.loads(self.baixar_arquivo(arquivo_id).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as erro:
            raise GDriveError(
                f"O arquivo '{arquivo_id}' não tem um conteúdo JSON válido: {erro}"
            ) from erro

    def obter_arquivo(self, arquivo_id: str) -> DriveItem | None:
        """Consulta um arquivo pelo identificador."""
        item = self.estado.itens.get(arquivo_id)
        if item is None or item.lixeira:
            return None
        return self._item_de(item)

    def enviar_arquivo(self, nome: str, conteudo: bytes, pasta_id: str) -> str:
        """Grava um arquivo numa pasta."""
        self._exigir_pasta(pasta_id)
        item = self._novo_item(nome, _mime_do_nome(nome), pasta_id)
        item.conteudo = conteudo
        return item.id

    # ------------------------------------------------------------------
    # Internos
    # ------------------------------------------------------------------

    def _novo_item(self, nome: str, mime_type: str, pai: str | None) -> _Item:
        """Cria um item e o guarda no estado."""
        self.estado.contador += 1
        item = _Item(
            id=f"item-{self.estado.contador}",
            nome=nome,
            mime_type=mime_type,
            pai=pai,
            modificado_em=datetime.now(UTC).isoformat(),
        )
        self.estado.itens[item.id] = item
        return item

    def _filhos(self, pasta_id: str) -> list[DriveItem]:
        """Os itens que são filhos diretos da pasta."""
        self._exigir_pasta(pasta_id)
        return [
            self._item_de(item)
            for item in self.estado.itens.values()
            if item.pai == pasta_id and not item.lixeira
        ]

    def _buscar(self, pasta_id: str, nome: str, achados: list[DriveItem]) -> None:
        """Percorre a árvore procurando o nome, e junta o que achar."""
        for item in self._filhos(pasta_id):
            if item.name == nome:
                achados.append(item)
            if item.mime_type == self.MIME_PASTA:
                self._buscar(item.id, nome, achados)

    def _renomear(self, item_id: str, nome: str) -> None:
        """Muda o nome de um item."""
        item = self.estado.itens.get(item_id)
        if item is None or item.lixeira:
            raise NotFoundError(f"O item '{item_id}' não existe no Drive.")
        item.nome = nome
        item.modificado_em = datetime.now(UTC).isoformat()

    def _mover(self, item_id: str, destino_id: str) -> None:
        """Muda a pasta que contém o item."""
        item = self.estado.itens.get(item_id)
        if item is None or item.lixeira:
            raise NotFoundError(f"O item '{item_id}' não existe no Drive.")
        self._exigir_pasta(destino_id)
        item.pai = destino_id
        item.modificado_em = datetime.now(UTC).isoformat()

    def _exigir_pasta(self, pasta_id: str) -> None:
        """Recusa a operação quando a pasta não existe."""
        item = self.estado.itens.get(pasta_id)
        if item is None or item.lixeira or item.mime_type != self.MIME_PASTA:
            raise NotFoundError(f"A pasta '{pasta_id}' não existe no Drive.")

    def _item_de(self, item: _Item) -> DriveItem:
        """Monta o item do Drive a partir do que está guardado."""
        return DriveItem(
            id=item.id,
            name=item.nome,
            mime_type=item.mime_type,
            size=len(item.conteudo) if item.conteudo else None,
            md5_checksum=hashlib.md5(item.conteudo).hexdigest() if item.conteudo else "",
            modified_time=item.modificado_em,
            web_url=f"mem://arquivo/{item.id}",
            parents=(item.pai,) if item.pai else (),
            trashed=item.lixeira,
        )


def _mime_do_nome(nome: str) -> str:
    """Devolve o tipo do conteúdo de um arquivo, pelo nome."""
    tipo, _ = mimetypes.guess_type(nome)
    return tipo or "application/octet-stream"
