# Explainability

Explique como uma feature, software, fluxo, integração, trecho de código ou arquitetura funciona na prática.
Use quando o usuário pedir “me explica”, “como funciona”, “por que isso acontece”, “qual o impacto”,
“quero entender profundamente”, “ainda não entendi” ou uma explicação visual de uma decisão ou achado técnico.
Comece pelo efeito no produto, acompanhe um exemplo realista e aprofunde a parte técnica conforme a dúvida.

O leitor deve conseguir contar o que acontece, explicar por quê e prever o resultado se uma condição mudar.
Responda em português do Brasil, salvo preferência do usuário. Use os nomes que aparecem no produto.

## Comece pela dúvida

Responda à pergunta na primeira frase. Se ela admite sim ou não, dê a resposta e a condição que a altera.
Para um sistema inteiro, diga quem o usa, para quê e qual resultado recebe.

Identifique a distinção que destrava o entendimento. Por exemplo, o que o botão confirma, quando o efeito
aparece e quem consegue vê-lo podem ser três perguntas diferentes.

Use frases curtas e verbos concretos. Apresente cada termo técnico quando ele explicar algo que o leitor
acabou de observar. Traduza erros em consequências. “O servidor recusou a edição e a equipe continua
vendo o texto antigo” explica mais que o código HTTP sozinho.

## Siga uma história do começo ao fim

Escolha uma pessoa, um objetivo e um objeto reconhecível. Reaproveite o exemplo do usuário quando houver.

Mostre como a situação começa, qual ação a pessoa executa, quem decide, o que muda e o que cada pessoa
percebe no final. Para uma API, o protagonista pode ser o sistema que fez a chamada.

Mostre primeiro o caminho comum. Para explicar uma exceção, mantenha o mesmo exemplo e mude uma condição
por vez. Se a pergunta envolve uma mudança de comportamento, compare o antes e o depois no mesmo cenário.
Se o foco for uma falha, aponte a etapa exata em que o resultado diverge e quem sente o efeito.

## Desenhe o que é difícil acompanhar

Escolha a menor representação que esclarece a dúvida. Prefira texto monoespaçado legível no terminal.

- Fluxo com setas e ramificações para ações, decisões e estados. Nomeie quem toma cada decisão.
- Tabela para regras que se combinam, alternativas ou permissões. Mantenha as condições comparáveis.
- Linha do tempo para concorrência. Mostre quem leu ou gravou o quê e em qual ordem.
- Mapa de componentes para arquitetura. Rotule as setas com o dado ou pedido que atravessa cada fronteira.

Coloque o visual perto da pergunta que ele responde. Explique em uma frase o que o leitor pode concluir dele.
Em explicações longas, use outro visual quando surgir uma relação diferente. Para uma dúvida pontual,
um único exemplo ou uma seta pode bastar.

## Aprofunde em camadas

Deixe o leitor parar cedo com uma resposta correta. Use títulos em forma de perguntas do leitor quando
a explicação tiver várias partes. Escolha as camadas que respondem ao pedido.

- **Produto.** Que problema existia? Mostre o efeito para quem usa a funcionalidade.
- **Funcionamento.** Siga uma ação pela interface, serviço e dados até a resposta. Inclua apenas os
  componentes envolvidos. Diga onde a regra é aplicada e qual informação determina o resultado.
- **Arquitetura.** Quando o usuário pedir avaliação, explique por que a solução faz sentido, qual custo
  introduz, quem paga esse custo e em que situação uma alternativa seria melhor. Compare as alternativas
  pelos mesmos critérios. Dê uma recomendação condicional e indique o que mudaria sua avaliação.
- **Verificação.** Quando fizer diferença, mostre como repetir o cenário, o resultado esperado e o que foi
  efetivamente observado. Em análises extensas, feche com as decisões que dependem de resposta do usuário.

Se o usuário disser que ainda está confuso, encontre o passo implícito. Troque a representação, reduza o
cenário ou mostre dois desfechos mudando uma variável. Responda só à dúvida restante. Se houver um erro
na explicação anterior, corrija-o explicitamente.

## Preserve a precisão

Em sistemas reais, confira a versão relevante e siga o fluxo nas fontes disponíveis antes de descrever
o comportamento. Uma especificação documenta a intenção. O código mostra a regra implementada. Um teste
mostra o resultado no cenário e ambiente exercitados. Cite as fontes perto da afirmação quando disponíveis.

Marque exemplos inventados como ilustrativos. Separe comportamento observado, interpretação e proposta
quando essa diferença afetar uma decisão. Se houver conflito entre fontes, explique a consequência e
leve a dúvida de produto ao usuário. Um pedido de explicação, por si só, autoriza apenas a explicação.

## Exemplo ilustrativo de resposta

**Pergunta — Por que recebi “exportação solicitada” e ainda não tenho um arquivo?**

O sistema recebeu seu pedido. O arquivo fica disponível quando termina a geração.

Imagine que Ana pediu o relatório de vendas de março. Assim que o pedido entra na fila, Ana já pode
continuar trabalhando. O botão de download depende do que acontece depois.

```text
Ana clica em Exportar
        ↓
Pedido entra na fila  ← Ana vê “Exportação solicitada”
        ↓
Serviço gera o arquivo
        ├─ Concluiu → Ana pode baixar o relatório
        └─ Falhou   → Ana vê a falha e pode tentar de novo
```

Se a geração falhar, as duas mensagens fazem sentido. A primeira confirma que o sistema recebeu o pedido.
A segunda informa o resultado de tentar gerar o arquivo.

Por que fazer em duas etapas? Um relatório grande pode demorar. A fila libera a tela de Ana enquanto
o serviço trabalha. Em troca, o sistema precisa mostrar o andamento e avisar quando o arquivo estiver pronto.

Use esse exemplo como referência de clareza e ritmo. Adapte a história, o visual e a profundidade ao assunto.
