# Política de validação por impacto (TIA)

Status: política aprovada pelo responsável do projeto; implementação automatizada pendente.
Escopo: todo o repositório, todas as RUNs e agentes. Não modifica os gates de publicação existentes.

## 1. Modos
- Desenvolvimento: comparar o candidato com a última base certificada compatível, não apenas com o commit imediatamente anterior. Selecionar testes diretos e dependentes transitivos, contratos relevantes e verificações essenciais. Usar a versão Python efetiva da produção, identificada no manifesto de deploy; se desconhecida, manter a matriz vigente.
- Correção: repetir testes que falharam, seus dependentes e todos os impactos acumulados ainda não certificados.
- Certificação final: regressão integral e matriz suportada antes de merge/publicação no main; validar o candidato combinado com main atual. Mudança posterior invalida a prova correspondente.
- CI verde não substitui evidência live/física quando necessária.

## 2. Seleção conservadora
| Área alterada | Escopo mínimo |
|---|---|
| Contexto, identidade, memória | compilação, recuperação, privacidade, contratos de diálogo e consumidores |
| Providers e geração | adaptadores, orçamento, schema, failover, quotas, contratos de resposta |
| Streaming e mensagens | concorrência, causalidade, filas, idempotência, entrega, recuperação |
| Banco e migrations | persistência, migrações, compatibilidade e consumidores |
| Visual | rig, renderização, contratos de integração afetados |
| Voz | TTS/STT, áudio e contratos de transporte afetados |
| Web | pesquisa, browser, fontes, privacidade e contratos afetados |
| Documentação isolada | links e consistência documental; não dispensa gate final |
| Dependências, CI, deploy, configuração, segurança, módulos compartilhados | regressão integral até prova de isolamento |
| Caminho desconhecido ou análise incompleta | regressão integral |

A tabela é orientação, não allowlist de exclusão. Considerar imports dinâmicos, plugins, schemas, fixtures, arquivos renomeados/removidos, configuração e dependências não Python. Sem mapeamento verificável, executar tudo. Não relaxar checks obrigatórios de segurança ou proteção de branch.

## 3. Evidências
Registrar SHA base/candidato, diff acumulado, áreas e dependências, testes selecionados, motivo de exclusões, versões do runtime/dependências, hashes relevantes, IDs de execução e resultados. Reutilizar resultado anterior somente com equivalência comprovada dos inputs do teste e ambiente; resultado reutilizado nunca significa teste reexecutado. Falta de evidência implica executar o teste. Nunca registrar secrets ou dados privados.

## 4. Implementação futura
Inventariar workflows e dependências; construir seletor determinístico com saída auditável (selecionados, dispensados, razões, fallback completo); testar cenários de impacto direto/transitivo, diff vazio, mudança de dependência, arquivos desconhecidos e falhas do seletor. Executar inicialmente em modo sombra, comparar com a CI integral, medir falsos negativos e tempo. Só ativar seleção após prova de cobertura, preservar checks requeridos e gate integral de promoção. Mudança do próprio seletor exige regressão completa. Não cancelar CI existente por introdução desta política.

## 5. Checkpoint de cada RUN
Atualizar diário e PR com impacto, comandos/workflows, resultados, limitações e gate seguinte. Separar implementação de certificação. Nunca promover automaticamente a produção com evidência parcial.
