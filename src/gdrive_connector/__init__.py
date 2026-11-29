"""Conector do Google Drive para projetos Python.

O pacote traz o **contrato** de um cliente de Drive (`ClienteDrive`), a
implementação que fala com o Google (`GoogleDriveClient`) e a implementação
que funciona em memória (`MemoryDriveClient`), para os testes.

Nenhuma regra de negócio mora aqui: o conector sabe falar com o Drive, e quem
compõe nomes de pasta, who organiza arquivos e quem interpreta o conteúdo é o
projeto consumidor.

```python
from gdrive_connector import GoogleDriveClient

cliente = GoogleDriveClient(
    credentials_path="client_secret.json",
    token_path="var/google_token.json",
    scopes=["https://www.googleapis.com/auth/drive.readonly"],
)
cliente.autorizar()
pasta = cliente.criar_pasta("Relatorios", pai_id="ID_DA_PASTA")
```
"""

from __future__ import annotations

from gdrive_connector.base import ClienteDrive, DriveFolder, DriveItem
from gdrive_connector.exceptions import (
    AuthenticationError,
    ConfigurationError,
    GDriveError,
    NotFoundError,
    PermissionDeniedError,
    TransientError,
)
from gdrive_connector.google_drive import GoogleDriveClient
from gdrive_connector.memory_client import MemoryDriveClient

__all__ = [
    "AuthenticationError",
    "ClienteDrive",
    "ConfigurationError",
    "DriveFolder",
    "DriveItem",
    "GDriveError",
    "GoogleDriveClient",
    "MemoryDriveClient",
    "NotFoundError",
    "PermissionDeniedError",
    "TransientError",
]

__version__ = "0.1.0"
