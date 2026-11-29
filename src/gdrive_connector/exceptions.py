"""Exceções do conector do Google Drive.

O conector é uma biblioteca: ele não conhece a regra de negócio de quem o
usa, e por isso os erros são **técnicos** e nomeados pelo que aconteceu —
falta de autorização, item que não existe, permissão negada —, e não pelo
efeito que eles provocam na aplicação consumidora.

A hierarquia é simples: `GDriveError` é a base de todas, e quem consome o
pacote pode capturar uma só exceção e continuar funcionando.
"""

from __future__ import annotations


class GDriveError(Exception):
    """Erro base do conector do Google Drive."""


class ConfigurationError(GDriveError):
    """Configuração ausente ou inconsistente.

    O arquivo de credenciais não existe, o JSON dele não é um cliente OAuth
    válido, ou a URI de redirecionamento aponta para fora da máquina.
    """


class AuthenticationError(GDriveError):
    """A conta não está autorizada, ou a autorização expirou.

    O token não está em disco, o Google recusou a autorização, ou a renovação
    do token expirado falhou.
    """


class NotFoundError(GDriveError):
    """O item pedido não existe no Drive.

    A pasta foi para a lixeira, o identificador não corresponde a nada, ou o
    item existe mas é de outro tipo.
    """


class PermissionDeniedError(GDriveError):
    """A conta não tem permissão para a operação.

    Quase sempre é o **escopo**: `drive.file` alcança apenas o que o próprio
    conector criou, e ler o que o cliente soltou na pasta exige `drive`.
    """


class TransientError(GDriveError):
    """Falha passageira: rede, limite de taxa ou indisponibilidade do Drive.

    A operação pode ser tentada de novo; o erro não aponta problema de
    configuração nem de permissão.
    """
