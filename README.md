# 🖥️ Simulador de Memória Virtual

> **UNISINOS — Análise e Aplicação de Sistemas Operacionais**  
> Prof. Cristiano Bonato Both · 2026/01 · Segundo Trabalho Prático

Simulador de paginação virtual implementado em Python com **multithreading**, tradução de endereços pela **MMU**, detecção de **page fault** e substituição de páginas via algoritmo **LRU**.

---

## 📋 Sumário

- [Especificação do Sistema](#-especificação-do-sistema)
- [Arquitetura da Solução](#-arquitetura-da-solução)
- [Estruturas de Dados](#-estruturas-de-dados)
- [Tradução de Endereços](#-tradução-de-endereços)
- [Algoritmo LRU](#-algoritmo-de-substituição-lru)
- [Multithreading](#-multithreading)
- [Como Executar](#-como-executar)
- [Resultados](#-resultados)
- [Critérios de Avaliação](#-critérios-de-avaliação)

---

## ⚙️ Especificação do Sistema

O simulador implementa o sistema fictício definido no enunciado:

| Parâmetro | Valor | Detalhamento |
|-----------|-------|--------------|
| Memória Principal | 64 KB | 8 frames de 8 KB cada |
| Memória Virtual | 1 MB | 128 páginas de 8 KB cada |
| Tamanho de Página/Frame | 8 KB | 8 × 1024 = 8.192 bytes |
| Algoritmo de Substituição | LRU | Least Recently Used |
| Técnica de Concorrência | Multithreading | 3 processos leves (threads) |
| Processos simulados | 3 | P0 = 200 KB · P1 = 80 KB · P2 = 40 KB |

---

## 🏗️ Arquitetura da Solução

O projeto é composto por **5 classes principais**, cada uma com responsabilidade bem definida:

```
┌──────────────────────────────────────────────────────────────────┐
│                         PROCESSO LEVE                            │
│                      (ProcessThread)                             │
│          Gera acessos aleatórios ao espaço virtual               │
└───────────────────────────┬──────────────────────────────────────┘
                            │ endereço virtual
                            ▼
┌──────────────────────────────────────────────────────────────────┐
│                            MMU                                   │
│  1. Consulta a tabela de páginas do processo                     │
│  2. Traduz endereço virtual → físico                             │
│  3. Detecta page fault se página ausente                         │
│  4. Executa LRU quando necessário                                │
└────────────────┬──────────────────────────┬──────────────────────┘
                 │                          │
                 ▼                          ▼
┌───────────────────────┐     ┌─────────────────────────────────┐
│    PageTable          │     │        PhysicalMemory           │
│  (por processo)       │     │  64 KB · 8 frames de 8 KB       │
│  valid · frame        │     │  Protegida por threading.Lock   │
│  dirty · last_used    │     └─────────────────────────────────┘
└───────────────────────┘
                 │ carrega dados de
                 ▼
┌──────────────────────────────────────────────────────────────────┐
│                       VirtualMemory                              │
│  1 MB por processo · 128 páginas · dados pseudo-aleatórios       │
└──────────────────────────────────────────────────────────────────┘
```

---

## 🗂️ Estruturas de Dados

### `VirtualMemory`
Representa o espaço de endereçamento virtual de **1 MB** de cada processo. Os dados são inicializados com valores pseudo-aleatórios determinísticos (semente = `process_id × 1000`), simulando o conteúdo real de um processo em disco.

```python
class VirtualMemory:
    process_id: int
    size_bytes: int        # entre 1 byte e 1 MB
    data: bytearray        # conteúdo do processo (1 MB máx.)
```

### `PhysicalMemory`
Representa os **8 frames** de 8 KB da memória principal (64 KB total). Cada frame armazena qual processo/página está carregado e os dados brutos. Protegida por `threading.Lock` para acesso concorrente seguro.

```python
frames[frame_num] = {
    "process_id": int,   # qual processo ocupa o frame
    "page_num":   int,   # qual página está carregada
    "data":       bytearray(8192)
}
```

### `PageTableEntry`
Entrada da tabela de páginas por processo:

| Campo | Tipo | Descrição |
|-------|------|-----------|
| `valid` | bool | Bit de presença — página está na memória física? |
| `frame` | int | Número do frame onde a página está carregada |
| `dirty` | bool | Página foi modificada? (dirty bit) |
| `last_used` | int | Timestamp do último acesso (usado pelo LRU) |

### `MMU`
Núcleo do simulador. Mantém um dicionário de tabelas de páginas por processo (`pid → PageTable`) e um contador global de clock para o LRU.

---

## 🔄 Tradução de Endereços

A decomposição do endereço segue diretamente do tamanho de página = 8 KB = 2¹³ bytes:

```
ENDEREÇO VIRTUAL (20 bits para cobrir 1 MB = 2²⁰):

  ┌─────────────────────┬─────────────────────────────────┐
  │  Bits [19 .. 13]    │       Bits [12 .. 0]            │
  │  Número da Página   │     Offset dentro da Página     │
  │  7 bits → 0..127   │     13 bits → 0..8191           │
  └─────────────────────┴─────────────────────────────────┘

ENDEREÇO FÍSICO (16 bits para cobrir 64 KB = 2¹⁶):

  ┌─────────────────────┬─────────────────────────────────┐
  │  Bits [15 .. 13]    │       Bits [12 .. 0]            │
  │  Número do Frame    │     Offset dentro do Frame      │
  │  3 bits → 0..7     │     13 bits → 0..8191           │
  └─────────────────────┴─────────────────────────────────┘
```

**Em código:**
```python
page_num  = virtual_addr >> 13           # divide por 8192
offset    = virtual_addr & (PAGE_SIZE-1) # resto da divisão por 8192
phys_addr = frame_num * PAGE_SIZE + offset
```

**Fluxo de tradução na MMU:**

```
VA recebido
    │
    ├─ Extrai número da página e offset
    │
    ├─ Consulta PageTable[processo][página]
    │
    ├─ valid == True?
    │       │
    │      SIM ──► Endereço físico = frame * 8192 + offset → lê byte → HIT ✓
    │       │
    │      NÃO ──► PAGE FAULT
    │               │
    │               ├─ Há frame livre?
    │               │       │
    │               │      SIM ──► Carrega página no frame livre
    │               │       │
    │               │      NÃO ──► Executa LRU → evita página → carrega nova
    │               │
    │               └─ Atualiza PageTable → lê byte → retorna
```

---

## ♻️ Algoritmo de Substituição: LRU

O **LRU (Least Recently Used)** foi escolhido por aproximar-se bem do comportamento ótimo na prática, aproveitando a **localidade temporal** dos acessos.

### Como funciona:

1. Cada `PageTableEntry` mantém um campo `last_used` com o valor do clock global no momento do último acesso.
2. Quando todos os 8 frames estão ocupados e ocorre um page fault, a MMU varre todas as páginas válidas de todos os processos.
3. A página com o menor `last_used` — a menos recentemente usada — é escolhida como **vítima**.
4. O frame é liberado, a entrada na tabela do processo vítima é invalidada (`valid = False`), e a nova página é carregada.

```python
# Coleta todos os frames com seus timestamps
candidates = [(pte.last_used, pid, pg_idx, pte.frame)
              for pid, pt in page_tables.items()
              for pg_idx, pte in enumerate(pt.entries) if pte.valid]

# Escolhe o menor timestamp
candidates.sort(key=lambda x: x[0])
_, victim_pid, victim_page, victim_frame = candidates[0]
```

### Por que LRU?

| Algoritmo | Vantagem | Desvantagem |
|-----------|----------|-------------|
| FIFO | Simples | Ignora padrão de uso real |
| **LRU** | **Aproveita localidade temporal** | **Custo de timestamp** |
| Ótimo (OPT) | Menor taxa de faltas | Requer conhecimento futuro (impossível na prática) |

---

## 🧵 Multithreading

O simulador usa a técnica de **processos leves (threads)** via `threading.Thread`. Cada `ProcessThread` representa um processo leve independente gerando acessos aleatórios:

```python
class ProcessThread(threading.Thread):
    def run(self):
        for i in range(self.num_accesses):
            virtual_addr = self.rng.randint(0, max_addr)
            phys_addr, byte_val = self.mmu.translate(self.process_id, virtual_addr)
            time.sleep(0.01)  # simula tempo de execução entre instruções
```

A **segurança de concorrência** é garantida por:
- `threading.Lock` na `PhysicalMemory` (controle de frames)
- `threading.Lock` na `MMU` (tradução atômica: consulta + carga + atualização da tabela)

Isso garante que dois processos não possam carregar a mesma página no mesmo frame simultaneamente.

---

## 🚀 Como Executar

**Requisitos:** Python 3.9+ e ReportLab (para geração do PDF).

```bash
# 1. Clonar o repositório
git clone https://github.com/seu-usuario/simulador-memoria-virtual.git
cd simulador-memoria-virtual

# 2. Instalar dependência
pip install reportlab

# 3. Executar
python simulador_memoria_virtual.py
```

O simulador imprime todo o log na saída padrão e gera automaticamente o arquivo `relatorio_simulador.pdf` com os resultados completos.

---

## 📊 Resultados

A simulação foi executada com **3 processos concorrentes** em duas fases:

### Fase 1 — Carga inicial (P0 sequencial)
P0 acessa 8 páginas sequenciais, populando todos os 8 frames disponíveis:

```
[t=0001] [FAULT] P0 | página 0 → frame 0 carregado   (0xC5)
[t=0002] [FAULT] P0 | página 1 → frame 1 carregado   (0x1E)
...
[t=0008] [FAULT] P0 | página 7 → frame 7 carregado   (0x03)
```

### Fase 2 — Acessos concorrentes (threads P0, P1, P2)
Com a memória cheia, os acessos de P1 e P2 acionam o LRU repetidamente:

```
[t=0010] [FAULT] P2 | página 2 → LRU remove P0/página 1 → frame 1
[t=0011] [FAULT] P1 | página 6 → LRU remove P0/página 2 → frame 2
[t=0012] [HIT]   P0 | página 3 → frame 3    ✓
[t=0013] [HIT]   P2 | página 2 → frame 1    ✓
```

### Estado final da Memória Principal

| Frame | Processo | Página | End. Físico | Byte[0] |
|-------|----------|--------|-------------|---------|
| 0 | P1 | 9 | 0x00000 | 0xB6 |
| 1 | P1 | 2 | 0x02000 | 0x19 |
| 2 | P0 | 7 | 0x04000 | 0x03 |
| 3 | P0 | 8 | 0x06000 | 0x89 |
| 4 | P0 | 0 | 0x08000 | 0xC5 |
| 5 | P1 | 3 | 0x0A000 | 0x35 |
| 6 | P2 | 1 | 0x0C000 | 0xB0 |
| 7 | P0 | 23 | 0x0E000 | 0xE7 |

### Resultados por Processo

**P0** (200 KB · 6 acessos):

| # | Endereço Virtual | Endereço Físico | Byte |
|---|-----------------|-----------------|------|
| 1 | 0x00028EC5 | 0x00000EC5 | 0x60 (96) |
| 2 | 0x00007200 | 0x00007200 | 0x5E (94) |
| 3 | 0x0000199C | 0x0000999C | 0x6A (106) |
| 4 | 0x0002F759 | 0x0000F759 | 0x2D (45) |
| 5 | 0x000119A1 | 0x000079A1 | 0x08 (8) |
| 6 | 0x0000FAC4 | 0x00005AC4 | 0x7A (122) |

**P1** (80 KB · 5 acessos):

| # | Endereço Virtual | Endereço Físico | Byte |
|---|-----------------|-----------------|------|
| 1 | 0x0000CED6 | 0x00004ED6 | 0xA0 (160) |
| 2 | 0x0000C2F2 | 0x000042F2 | 0xB9 (185) |
| 3 | 0x00006670 | 0x0000A670 | 0x73 (115) |
| 4 | 0x000132E9 | 0x000012E9 | 0x8F (143) |
| 5 | 0x00005B8B | 0x00003B8B | 0x7B (123) |

**P2** (40 KB · 4 acessos):

| # | Endereço Virtual | Endereço Físico | Byte |
|---|-----------------|-----------------|------|
| 1 | 0x000040B2 | 0x000020B2 | 0xE0 (224) |
| 2 | 0x0000536E | 0x0000336E | 0x83 (131) |
| 3 | 0x00003283 | 0x0000D283 | 0x22 (34) |
| 4 | 0x00003D90 | 0x0000DD90 | 0x37 (55) |

### Estatísticas Gerais da MMU

| Métrica | Valor |
|---------|-------|
| Acessos totais | 23 |
| Faltas de página | 19 |
| Substituições LRU | 11 |
| Hits (página presente) | 4 |
| Taxa de page fault | 82,6% |
| Taxa de hit | 17,4% |

> **Nota sobre a taxa de page fault:** a taxa elevada (82,6%) é esperada neste cenário — apenas **8 frames** disputados por **3 processos concorrentes** com acessos aleatórios a regiões distintas da memória, sem localidade espacial. Em sistemas reais com programas com boa localidade de referência, essa taxa tende a cair drasticamente após o aquecimento inicial.

---

## ✅ Critérios de Avaliação

| # | Critério | Implementação |
|---|----------|---------------|
| 1 | Clareza e organização da apresentação | Log detalhado + relatório PDF com fundo preto e saída formatada |
| 2 | Aderência ao enunciado | 64 KB físico · 1 MB virtual · 8 KB/página · MMU · ≥2 threads |
| 3 | Modelagem da memória virtual (1 MB) | Classe `VirtualMemory` com 128 páginas de 8 KB |
| 4 | Modelagem da memória principal (64 KB) | Classe `PhysicalMemory` com 8 frames de 8 KB |
| 5 | Implementação da tabela de páginas | `PageTable` + `PageTableEntry` (valid, frame, dirty, last_used) |
| 6 | Tradução de endereços pela MMU | Decomposição de 20 bits em página (7) + offset (13) |
| 7 | Detecção e tratamento de page fault | Fluxo completo: detecção → carga → atualização da tabela |
| 8 | Gerenciamento de frames livres | Verificação de `free_frames()` antes de acionar LRU |
| 9 | Algoritmo de substituição | LRU por timestamp global (`last_used`) |
| 10 | Visualização dos resultados | Saída padrão formatada + PDF com tabelas e log completo |

---

## 📁 Estrutura do Repositório

```
simulador-memoria-virtual/
├── simulador_memoria_virtual.py   # código-fonte completo
└── README.md                      # este arquivo
```

---

## 👤 Autor

Desenvolvido por **Diogo** para a disciplina de Análise e Aplicação de Sistemas Operacionais — UNISINOS 2026/01.
