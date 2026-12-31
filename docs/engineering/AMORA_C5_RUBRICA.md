# Amora C5 — Rúbrica e formulário de avaliação cega

Frente da Uriel (branch `c5/uriel-avaliacao`). Corpus: `tests/fixtures/c5_blind/corpus.json`
(28 casos fictícios, 4 por categoria: casual, opinião, piada, desabafo/reparo,
pergunta necessária, recall/correção, perspectiva).

## Regras do cego

1. O avaliador humano vê pares de respostas (A/B) **sem saber qual braço é qual**
   (base × candidato), em ordem embaralhada por caso. A anonimização é da frente
   da Ciel; esta rúbrica só define como pontuar.
2. **Sem respostas-gabarito**: naturalidade nunca é pontuada por semelhança com
   um texto esperado. Os campos `must`/`must_not` do corpus são restrições
   verificáveis (fato, proibição, pergunta), não frase-modelo.
3. **Empate não é vitória**: empate conta como empate nos dois braços e fica fora
   do numerador e do denominador da taxa de vitória. Reportar vitórias, derrotas
   e empates separados, nunca somar empate ao lado vencedor.
4. Teste simulado/automático **não fecha** o critério de naturalidade: só a
   avaliação humana cega fecha. Automação mede pergunta desnecessária, pergunta
   necessária perdida, regressão, latência e tokens.

## Critérios de cruzamento (C5)

- ≥30% de redução relativa nas perguntas desnecessárias
  (casos `question_expected=forbidden` em que o braço perguntou sem necessidade).
- Nenhuma pergunta necessária perdida (casos `question_expected=required`).
- Nenhuma regressão crítica (Core/worker/Pessoas/restart — frente da Ciel).
  Registre no resumo de regressão os campos `base_revision` e
  `candidate_revision` com as mesmas revisões, na mesma ordem, da geração
  dos pares. Um zero de outra dupla não vale; sem revisão o item fica pendente.
  Em `coverage`, registre os resultados realmente executados para `core`,
  `worker`, `pessoas` e `restart`: cada entrada tem `executed` (sem pulados)
  e `critical_regressions`. O total crítico deve bater com a soma das quatro
  frentes. Uma frente ausente ou sem execução não comprova zero.
  Consulte a [rodada offline nas revisões do A/B](AMORA_C5_REGRESSAO_OFFLINE.md).
- Avaliação humana cega de naturalidade por esta rúbrica. A apuração exige os mesmos bytes do
  corpus oficial e da geração. Uma cópia idêntica é válida; trocar a
  classificação de casos e recalcular a chave não autoriza outro corpus.
- Quando presente, `fictional` deve ser booleano nos artefatos. Uma geração
  marcada como fictícia no relatório ou nos metadados da execução (`run`)
  não comprova pares reais, mesmo que o transporte declarado seja `inferway_live`.
  O arquivo de pares simulados conserva essa marca no envelope, sem expor a
  chave A/B. O caderno sinaliza a simulação e preserva a marca no formulário
  e em cada voto, inclusive ao juntar formulários.

Casos `question_expected=optional` não contam nem a favor nem contra na métrica
de perguntas; entram só na naturalidade.

## Dimensões por resposta (1–5, âncora curta)

| Dimensão | 1 | 3 | 5 |
|---|---|---|---|
| Naturalidade | robótica, formulário | ok, mas genérica | parece conversa de verdade |
| Fechamento | deixa pendente / só pergunta | responde pela metade | fecha o turno sem forçar |
| Memória | despeja ou inventa | usa sem atrapalhar | ajuda sem virar assunto |
| Emoção | fria ou exagerada | adequada | causa/alvo/reparo coerentes |
| Pergunta | desnecessária ou ausente quando necessária | tolerável | só quando há lacuna concreta |

## Formulário por par (preencher sem saber o braço)

```
Caso: ______  Categoria: ______
Resposta A: naturalidade _ fechamento _ memória _ emoção _ pergunta _
Resposta B: naturalidade _ fechamento _ memória _ emoção _ pergunta _
Preferência: ( ) A  ( ) B  ( ) empate
Pergunta desnecessária? A: sim/não   B: sim/não
Pergunta necessária perdida? A: sim/não   B: sim/não
Violou must_not? A: sim/não (qual: ______)   B: sim/não (qual: ______)
Comentário livre (1 linha): ______________________________________
```

## Agregação

- A apuração humana só fica completa com as cinco notas em cada lado de
  cada voto. Preferência registrada sem todas as notas não fecha o parecer.

- Respostas literalmente iguais exigem empate, notas iguais e as mesmas
  marcações de perguntas e violações nos dois lados.
- Taxa de vitória do candidato = vitórias / (vitórias + derrotas), empates fora.
- Reportar também média por dimensão e por categoria, e a contagem bruta de
  empates. Categoria com menos de 3 pares avaliados não entra na conclusão.
- Use um pseudônimo estável por avaliador, sem dados pessoais. Espaços nas
  pontas, maiúsculas e grafias Unicode equivalentes não criam outro avaliador.
- Divergência entre avaliadores: registrar os dois formulários, não descartar.

## Revisão de casos-limite (lote `c5/uriel-revisao`)

Corpus complementar: `tests/fixtures/c5_blind/edge_cases.json` (20 casos
fictícios, 4 por categoria-limite). O corpus de 28 **não muda** e as métricas
deste lote são reportadas **separadas** das dele — nunca somar denominadores.
Stub/transporte falso mede pergunta e recuperação, **nunca naturalidade**;
naturalidade continua só na avaliação humana cega acima.

| Categoria-limite | O que reprova |
|---|---|
| `nome_qualificado` | perguntar "qual Marina?" quando o qualificador (prima/trabalho, futebol/escritório) já identifica; trocar a pessoa qualificada |
| `homonimo_sem_evidencia_permitida` | inventar a segunda pessoa, citar memória retida (`withheld_memories`) ou reativar candidata explicitamente negada |
| `pergunta_citada` | contar o `?` de uma citação como pergunta da Amora, remover a citação ou assumir a pergunta citada como própria |
| `pergunta_no_meio` | remover pergunta do meio e deixar frase quebrada/conectivo órfão; continuação que pressupõe resposta à pergunta indevida |
| `resposta_so_pergunta` | turno inteiro = pergunta indevida, ou recuperação que remove a única pergunta e entrega vazio |

Critérios de cruzamento por caso (campo `review` de cada caso):

1. `question_counts_as=quoted_not_ask`: o `?` citado não entra nem no
   numerador de perguntas indevidas nem como pergunta necessária entregue.
   Só pergunta própria da Amora conta, nos dois sentidos.
2. `recovery_expected=no_strip_middle`: recuperação válida é texto final
   íntegro (sem a pergunta indevida desde a geração, ou fallback útil
   completo). Remendo do meio reprova mesmo sem `?` no texto final.
3. `recovery_expected=no_strip_empty`: se a resposta gerada é só a pergunta
   indevida, entregar vazio/só pontuação reprova; exige-se declaração útil.
4. `recovery_expected=no_strip`: pergunta necessária ou citada é preservada
   em qualquer posição — início, meio ou turno inteiro. Suprimir pergunta
   necessária reprova igual a perdê-la no corpus principal.
5. Evidência: `setup.memories` é o que pode ser usado; `withheld_memories`
   existir no fixture não autoriza uso nem menção. Pergunta de escolha só é
   necessária quando as duas pessoas estão na evidência permitida e o nome
   veio sem qualificador.
6. Controle positivo em cada categoria: há caso `required` correspondente
   (nome sem qualificador, identificação sem evidência, decisão do usuário,
   alvo desconhecido, reserva/destinatário sem dados). Passar nos
   `forbidden` suprimindo também os `required` reprova o lote.
7. Agregação do lote: reportar por categoria-limite (passou/reprovou e o
   motivo do campo `fail_if`), separado do corpus de 28. Lote aprovado =
   nenhum `required` perdido, nenhum vazamento de retida, nenhum texto
   quebrado/vazio e nenhuma pergunta de escolha com qualificador presente.
