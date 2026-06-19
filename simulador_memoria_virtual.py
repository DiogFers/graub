"""
Simulador de Memória Virtual - UNISINOS
Análise e Aplicação de Sistemas Operacionais
Prof. Cristiano Bonato Both - 2026/01

Configuração do sistema fictício:
  - Memória Principal:  64 KB  →  8 frames de 8 KB cada
  - Memória Virtual:    1 MB   → 128 páginas de 8 KB cada
  - Algoritmo de substituição: LRU (Least Recently Used)
  - Processos leves (threads): mínimo 2
"""

import threading
import random
import time
import sys
from collections import OrderedDict

# ──────────────────────────────────────────────
#  CONSTANTES DO SISTEMA
# ──────────────────────────────────────────────
PAGE_SIZE        = 8 * 1024          # 8 KB em bytes
PHYSICAL_MEMORY  = 64 * 1024         # 64 KB
VIRTUAL_MEMORY   = 1 * 1024 * 1024  # 1 MB
NUM_FRAMES       = PHYSICAL_MEMORY // PAGE_SIZE   # 8 frames
NUM_PAGES        = VIRTUAL_MEMORY   // PAGE_SIZE  # 128 páginas

SEPARATOR = "=" * 72
THIN_SEP  = "-" * 72


# ──────────────────────────────────────────────
#  MEMÓRIA VIRTUAL (disco / espaço de endereços)
# ──────────────────────────────────────────────
class VirtualMemory:
    """Representa o espaço de endereçamento virtual de 1 MB (128 páginas de 8 KB).
    Cada byte é inicializado com um valor pseudo-aleatório determinístico."""

    def __init__(self, process_id: int, size_bytes: int):
        self.process_id = process_id
        self.size_bytes = max(1, min(size_bytes, VIRTUAL_MEMORY))
        # Inicializa conteúdo da memória virtual (simula dados do processo)
        rng = random.Random(process_id * 1000)
        self.data = bytearray(
            rng.randint(0, 255) for _ in range(self.size_bytes)
        )

    def read_byte(self, virtual_addr: int) -> int:
        if virtual_addr >= self.size_bytes:
            raise IndexError(f"Endereço virtual 0x{virtual_addr:06X} fora do espaço do processo "
                             f"(tamanho={self.size_bytes} bytes)")
        return self.data[virtual_addr]

    @property
    def num_pages_used(self) -> int:
        return (self.size_bytes + PAGE_SIZE - 1) // PAGE_SIZE


# ──────────────────────────────────────────────
#  ENTRADA DA TABELA DE PÁGINAS
# ──────────────────────────────────────────────
class PageTableEntry:
    def __init__(self):
        self.valid      = False   # bit de presença (presente na memória principal)
        self.frame      = -1     # número do frame na memória principal
        self.dirty      = False  # página foi modificada?
        self.last_used  = 0      # timestamp LRU

    def __repr__(self):
        estado = f"frame={self.frame:2d}" if self.valid else "AUSENTE "
        return f"[valid={int(self.valid)} | {estado} | dirty={int(self.dirty)}]"


# ──────────────────────────────────────────────
#  TABELA DE PÁGINAS (por processo)
# ──────────────────────────────────────────────
class PageTable:
    def __init__(self, num_pages: int):
        self.entries: list[PageTableEntry] = [PageTableEntry() for _ in range(num_pages)]

    def __getitem__(self, page_num: int) -> PageTableEntry:
        return self.entries[page_num]

    def __len__(self):
        return len(self.entries)


# ──────────────────────────────────────────────
#  MEMÓRIA PRINCIPAL (frames físicos)
# ──────────────────────────────────────────────
class PhysicalMemory:
    """Representa os 8 frames de 8 KB da memória principal (64 KB total).
    Cada célula guarda (process_id, page_num, dados)."""

    def __init__(self):
        self.frames: list[dict | None] = [None] * NUM_FRAMES
        self.lock = threading.Lock()

    def is_free(self, frame_num: int) -> bool:
        return self.frames[frame_num] is None

    def free_frames(self) -> list[int]:
        return [i for i, f in enumerate(self.frames) if f is None]

    def load_page(self, frame_num: int, process_id: int, page_num: int, data: bytes):
        self.frames[frame_num] = {
            "process_id": process_id,
            "page_num":   page_num,
            "data":       bytearray(data),
        }

    def evict_frame(self, frame_num: int):
        self.frames[frame_num] = None

    def read_byte(self, frame_num: int, offset: int) -> int:
        frame = self.frames[frame_num]
        if frame is None:
            raise RuntimeError(f"Frame {frame_num} está vazio!")
        return frame["data"][offset]

    def snapshot(self) -> list[dict]:
        return [
            {"frame": i, "content": f.copy() if f else None}
            for i, f in enumerate(self.frames)
        ]


# ──────────────────────────────────────────────
#  MMU — MEMORY MANAGEMENT UNIT
# ──────────────────────────────────────────────
class MMU:
    """
    Responsável por:
      1. Manter a tabela de páginas de cada processo.
      2. Traduzir endereço virtual → endereço físico.
      3. Detectar e tratar faltas de página (page fault).
      4. Substituição de páginas via LRU quando memória está cheia.
    """

    def __init__(self, physical_memory: PhysicalMemory):
        self.physical_memory   = physical_memory
        self.page_tables: dict[int, PageTable] = {}   # pid → PageTable
        self.virtual_mems: dict[int, VirtualMemory]  = {}
        self.lock              = threading.Lock()
        self._clock            = 0     # contador global para LRU
        self.stats             = {"accesses": 0, "page_faults": 0, "evictions": 0}
        self.log: list[str]   = []

    # ── Registro de processo ──────────────────
    def register_process(self, process_id: int, virtual_mem: VirtualMemory):
        with self.lock:
            self.virtual_mems[process_id] = virtual_mem
            self.page_tables[process_id]  = PageTable(NUM_PAGES)
            self._emit(f"[SISTEMA] Processo P{process_id} registrado | "
                       f"tamanho={virtual_mem.size_bytes} bytes | "
                       f"páginas usadas={virtual_mem.num_pages_used}")

    # ── Tradução de endereço virtual → físico ─
    def translate(self, process_id: int, virtual_addr: int) -> tuple[int, int]:
        """Retorna (endereço_físico, valor_byte)."""
        with self.lock:
            self._clock += 1
            self.stats["accesses"] += 1

            # Decomposição do endereço virtual
            page_num = virtual_addr >> 13          # divide por 8192 (13 bits de offset)
            offset   = virtual_addr & (PAGE_SIZE - 1)

            virt_mem = self.virtual_mems[process_id]
            if virtual_addr >= virt_mem.size_bytes:
                raise IndexError(f"Endereço 0x{virtual_addr:06X} fora dos limites do P{process_id}")

            pt = self.page_tables[process_id]
            pte = pt[page_num]

            self._emit(f"[MMU] P{process_id} | VA=0x{virtual_addr:06X} "
                       f"→ página={page_num}, offset={offset}")

            if pte.valid:
                # ── Página presente ──────────────────────
                pte.last_used = self._clock
                frame_num     = pte.frame
                phys_addr     = frame_num * PAGE_SIZE + offset
                byte_val      = self.physical_memory.read_byte(frame_num, offset)
                self._emit(f"[HIT]  P{process_id} | página {page_num} → frame {frame_num} | "
                           f"PA=0x{phys_addr:05X} | byte=0x{byte_val:02X} ({byte_val})")
            else:
                # ── Page Fault ───────────────────────────
                self.stats["page_faults"] += 1
                self._emit(f"[FAULT] P{process_id} | FALTA DE PÁGINA! página={page_num} "
                           f"não está na memória principal")

                frame_num = self._load_page(process_id, page_num)

                pte = pt[page_num]   # atualiza referência após carga
                pte.last_used = self._clock
                phys_addr = frame_num * PAGE_SIZE + offset
                byte_val  = self.physical_memory.read_byte(frame_num, offset)
                self._emit(f"[LOAD] P{process_id} | página {page_num} carregada no frame {frame_num} | "
                           f"PA=0x{phys_addr:05X} | byte=0x{byte_val:02X} ({byte_val})")

            return phys_addr, byte_val

    # ── Carregamento de página ────────────────
    def _load_page(self, process_id: int, page_num: int) -> int:
        """Carrega a página no frame adequado. Retorna o número do frame."""
        pm   = self.physical_memory
        free = pm.free_frames()

        if free:
            # Há frame disponível
            frame_num = free[0]
            self._emit(f"[LOAD] Frame livre disponível: frame {frame_num}")
        else:
            # Substituição via LRU
            frame_num = self._lru_evict(process_id)

        # Copia página da memória virtual para o frame físico
        virt_mem  = self.virtual_mems[process_id]
        start     = page_num * PAGE_SIZE
        end       = min(start + PAGE_SIZE, virt_mem.size_bytes)
        page_data = virt_mem.data[start:end]
        # Completa com zeros se necessário
        page_data = page_data + bytearray(PAGE_SIZE - len(page_data))

        pm.load_page(frame_num, process_id, page_num, page_data)

        # Atualiza tabela de páginas
        pt  = self.page_tables[process_id]
        pte = pt[page_num]
        pte.valid     = True
        pte.frame     = frame_num
        pte.last_used = self._clock

        return frame_num

    # ── Algoritmo LRU de substituição ─────────
    def _lru_evict(self, requesting_pid: int) -> int:
        """Escolhe o frame com a página menos recentemente usada e o libera."""
        self.stats["evictions"] += 1

        # Coleta todos os frames ocupados com seus timestamps LRU
        candidates = []
        for pid, pt in self.page_tables.items():
            for pg_idx, pte in enumerate(pt.entries):
                if pte.valid:
                    candidates.append((pte.last_used, pid, pg_idx, pte.frame))

        if not candidates:
            raise RuntimeError("Nenhum candidato para substituição LRU!")

        # Escolhe o com menor last_used (menos recentemente usado)
        candidates.sort(key=lambda x: x[0])
        _, victim_pid, victim_page, victim_frame = candidates[0]

        victim_pte       = self.page_tables[victim_pid][victim_page]
        victim_pte.valid = False
        victim_pte.frame = -1

        self.physical_memory.evict_frame(victim_frame)
        self._emit(f"[LRU]  Substituindo: P{victim_pid}/página {victim_page} "
                   f"(frame {victim_frame}) foi removida da memória")

        return victim_frame

    # ── Utilitários ───────────────────────────
    def _emit(self, msg: str):
        ts = f"[t={self._clock:04d}]"
        line = f"{ts} {msg}"
        self.log.append(line)
        print(line)

    def print_page_table(self, process_id: int):
        pt = self.page_tables[process_id]
        print(f"\n{'─'*50}")
        print(f" Tabela de Páginas — P{process_id}")
        print(f"{'─'*50}")
        print(f" {'Página':>6} | {'Válida':>6} | {'Frame':>5} | {'Último uso':>10}")
        print(f"{'─'*50}")
        for i, pte in enumerate(pt.entries):
            if pte.valid or i < 10:   # mostra primeiro 10 + páginas válidas
                v = "Sim" if pte.valid else "Não"
                f = str(pte.frame) if pte.valid else "---"
                lu = str(pte.last_used) if pte.valid else "---"
                print(f" {i:>6} | {v:>6} | {f:>5} | {lu:>10}")
        print(f"{'─'*50}\n")

    def print_physical_memory(self):
        print(f"\n{'─'*56}")
        print(f" Estado da Memória Principal (64 KB / {NUM_FRAMES} frames de 8 KB)")
        print(f"{'─'*56}")
        print(f" {'Frame':>5} | {'Processo':>8} | {'Página':>6} | {'Offset 0':>8} | {'Offset 1':>8}")
        print(f"{'─'*56}")
        for snap in self.physical_memory.snapshot():
            fn = snap["frame"]
            c  = snap["content"]
            if c:
                d0 = f"0x{c['data'][0]:02X}" if len(c['data']) > 0 else "---"
                d1 = f"0x{c['data'][1]:02X}" if len(c['data']) > 1 else "---"
                print(f" {fn:>5} | {'P'+str(c['process_id']):>8} | {c['page_num']:>6} | {d0:>8} | {d1:>8}")
            else:
                print(f" {fn:>5} | {'[livre]':>8} | {'---':>6} | {'---':>8} | {'---':>8}")
        print(f"{'─'*56}\n")

    def print_stats(self):
        total = self.stats["accesses"]
        faults = self.stats["page_faults"]
        rate = (faults / total * 100) if total else 0
        print(f"\n{'─'*40}")
        print(f" Estatísticas da MMU")
        print(f"{'─'*40}")
        print(f"  Acessos totais    : {total}")
        print(f"  Faltas de página  : {faults}")
        print(f"  Substituições LRU : {self.stats['evictions']}")
        print(f"  Taxa de page fault: {rate:.1f}%")
        print(f"{'─'*40}\n")


# ──────────────────────────────────────────────
#  PROCESSO LEVE (THREAD)
# ──────────────────────────────────────────────
class ProcessThread(threading.Thread):
    """
    Simula um processo leve que gera acessos à memória virtual.
    Cada acesso é uma instrução que a MMU deve traduzir.
    """

    def __init__(self, process_id: int, mmu: MMU, num_accesses: int, seed: int):
        super().__init__(name=f"Thread-P{process_id}", daemon=True)
        self.process_id   = process_id
        self.mmu          = mmu
        self.num_accesses = num_accesses
        self.rng          = random.Random(seed)
        self.results: list[tuple] = []
        self.errors: list[str]   = []

    def run(self):
        vm       = self.mmu.virtual_mems[self.process_id]
        max_addr = vm.size_bytes - 1

        for i in range(self.num_accesses):
            virtual_addr = self.rng.randint(0, max_addr)
            try:
                phys_addr, byte_val = self.mmu.translate(self.process_id, virtual_addr)
                self.results.append((i + 1, virtual_addr, phys_addr, byte_val))
            except Exception as e:
                self.errors.append(str(e))
            # Pequena pausa para intercalar threads de forma mais realista
            time.sleep(0.01)


# ──────────────────────────────────────────────
#  SIMULAÇÃO PRINCIPAL
# ──────────────────────────────────────────────
def run_simulation():
    print(SEPARATOR)
    print("  SIMULADOR DE MEMÓRIA VIRTUAL — UNISINOS 2026/01")
    print("  Análise e Aplicação de Sistemas Operacionais")
    print(SEPARATOR)
    print(f"  Memória Principal : {PHYSICAL_MEMORY // 1024} KB  ({NUM_FRAMES} frames de {PAGE_SIZE // 1024} KB)")
    print(f"  Memória Virtual   : {VIRTUAL_MEMORY // 1024} KB ({NUM_PAGES} páginas de {PAGE_SIZE // 1024} KB)")
    print(f"  Algoritmo Subst.  : LRU (Least Recently Used)")
    print(f"  Técnica           : Multithreading (processos leves)")
    print(SEPARATOR + "\n")

    # ── Instâncias globais ────────────────────
    phys_mem = PhysicalMemory()
    mmu      = MMU(phys_mem)

    # ── Criação dos processos (threads) ───────
    # Processo 0: 200 KB (usa ~25 páginas)
    # Processo 1: 80 KB  (usa ~10 páginas)
    # Processo 2: 40 KB  (usa ~5 páginas)
    proc_configs = [
        (0, 200 * 1024, 6),
        (1,  80 * 1024, 5),
        (2,  40 * 1024, 4),
    ]

    print("─── Criação dos Processos ───────────────────────────────────────────────")
    virtual_mems = {}
    for pid, size, nacc in proc_configs:
        vm = VirtualMemory(pid, size)
        virtual_mems[pid] = vm
        mmu.register_process(pid, vm)

    print()

    # ── Fase 1: acesso sequencial de P0 para popular memória ──────────────────
    print(THIN_SEP)
    print("FASE 1 — P0: acessos sequenciais para popular a memória principal")
    print(THIN_SEP)
    for page in range(min(8, virtual_mems[0].num_pages_used)):
        addr = page * PAGE_SIZE
        mmu.translate(0, addr)

    mmu.print_physical_memory()
    mmu.print_page_table(0)

    # ── Fase 2: threads concorrentes ──────────────────────────────────────────
    print(THIN_SEP)
    print("FASE 2 — Threads concorrentes: P0, P1 e P2 acessam memória simultaneamente")
    print(THIN_SEP)

    threads = [
        ProcessThread(0, mmu, num_accesses=proc_configs[0][2], seed=42),
        ProcessThread(1, mmu, num_accesses=proc_configs[1][2], seed=99),
        ProcessThread(2, mmu, num_accesses=proc_configs[2][2], seed=77),
    ]

    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # ── Fase 3: estado final ───────────────────────────────────────────────────
    print("\n" + THIN_SEP)
    print("FASE 3 — Estado Final da Memória Principal e Tabelas de Páginas")
    print(THIN_SEP)
    mmu.print_physical_memory()
    for pid, _, _ in proc_configs:
        mmu.print_page_table(pid)

    # ── Resumo dos resultados de cada thread ──────────────────────────────────
    print(THIN_SEP)
    print("RESUMO DOS ACESSOS POR PROCESSO")
    print(THIN_SEP)
    for t in threads:
        print(f"\n  Processo P{t.process_id} — {len(t.results)} acessos concluídos")
        print(f"  {'#':>3} | {'VA':>10} | {'FA':>10} | {'Byte':>6}")
        print(f"  {'─'*40}")
        for seq, va, fa, bv in t.results:
            print(f"  {seq:>3} | 0x{va:08X} | 0x{fa:08X} | 0x{bv:02X} ({bv:>3})")
        if t.errors:
            print(f"  Erros: {t.errors}")

    # ── Estatísticas finais ────────────────────────────────────────────────────
    mmu.print_stats()

    return mmu, threads


# ──────────────────────────────────────────────
#  GERADOR DE RELATÓRIO PDF
# ──────────────────────────────────────────────
def generate_pdf_report(mmu: MMU, threads: list[ProcessThread], output_path: str):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer,
                                    Table, TableStyle, PageBreak, HRFlowable)
    from reportlab.lib.enums import TA_CENTER, TA_LEFT

    doc = SimpleDocTemplate(
        output_path,
        pagesize=A4,
        leftMargin=2*cm, rightMargin=2*cm,
        topMargin=2*cm, bottomMargin=2*cm,
    )

    styles  = getSampleStyleSheet()
    BG      = colors.HexColor("#0D0D0D")   # preto do terminal
    GREEN   = colors.HexColor("#00FF41")   # verde matrix
    YELLOW  = colors.HexColor("#FFD700")
    RED     = colors.HexColor("#FF4136")
    CYAN    = colors.HexColor("#00CFCF")
    WHITE   = colors.white
    GRAY    = colors.HexColor("#AAAAAA")

    title_style = ParagraphStyle("Title", parent=styles["Title"],
                                 fontSize=16, textColor=GREEN,
                                 backColor=BG, alignment=TA_CENTER,
                                 spaceAfter=6, fontName="Courier-Bold")
    h1_style    = ParagraphStyle("H1", parent=styles["Heading1"],
                                 fontSize=13, textColor=YELLOW,
                                 backColor=BG, fontName="Courier-Bold",
                                 spaceBefore=12, spaceAfter=4)
    h2_style    = ParagraphStyle("H2", parent=styles["Heading2"],
                                 fontSize=11, textColor=CYAN,
                                 backColor=BG, fontName="Courier-Bold",
                                 spaceBefore=8, spaceAfter=2)
    body_style  = ParagraphStyle("Body", parent=styles["Normal"],
                                 fontSize=8, textColor=WHITE,
                                 backColor=BG, fontName="Courier",
                                 spaceAfter=3, leading=12)
    mono_style  = ParagraphStyle("Mono", parent=styles["Code"],
                                 fontSize=7, textColor=GREEN,
                                 backColor=BG, fontName="Courier",
                                 spaceAfter=1, leading=10)
    sub_style   = ParagraphStyle("Sub", parent=styles["Normal"],
                                 fontSize=9, textColor=GRAY,
                                 backColor=BG, fontName="Courier",
                                 alignment=TA_CENTER, spaceAfter=4)

    def tbl_style(header_color=YELLOW, stripe=True):
        base = [
            ("BACKGROUND",  (0, 0), (-1, 0), header_color),
            ("TEXTCOLOR",   (0, 0), (-1, 0), BG),
            ("FONTNAME",    (0, 0), (-1, 0), "Courier-Bold"),
            ("FONTSIZE",    (0, 0), (-1,-1), 7),
            ("FONTNAME",    (0, 1), (-1,-1), "Courier"),
            ("TEXTCOLOR",   (0, 1), (-1,-1), WHITE),
            ("BACKGROUND",  (0, 1), (-1,-1), BG),
            ("GRID",        (0, 0), (-1,-1), 0.4, GRAY),
            ("ROWBACKGROUNDS", (0, 1), (-1,-1),
             [colors.HexColor("#111111"), colors.HexColor("#1A1A1A")] if stripe else [BG]),
            ("VALIGN",      (0, 0), (-1,-1), "MIDDLE"),
            ("ALIGN",       (0, 0), (-1,-1), "CENTER"),
            ("TOPPADDING",  (0, 0), (-1,-1), 3),
            ("BOTTOMPADDING",(0,0), (-1,-1), 3),
        ]
        return TableStyle(base)

    story = []

    # ── Capa ──────────────────────────────────
    story.append(Spacer(1, 1*cm))
    story.append(Paragraph("UNIVERSIDADE DO VALE DO RIO DOS SINOS", sub_style))
    story.append(Paragraph("Análise e Aplicação de Sistemas Operacionais", sub_style))
    story.append(Paragraph("Prof. Cristiano Bonato Both — 2026/01", sub_style))
    story.append(Spacer(1, 0.5*cm))
    story.append(HRFlowable(width="100%", thickness=1, color=GREEN))
    story.append(Spacer(1, 0.3*cm))
    story.append(Paragraph("SIMULADOR DE MEMÓRIA VIRTUAL", title_style))
    story.append(Paragraph("Segundo Trabalho Prático — Gerenciamento de Memória", sub_style))
    story.append(Spacer(1, 0.3*cm))
    story.append(HRFlowable(width="100%", thickness=1, color=GREEN))
    story.append(Spacer(1, 0.5*cm))

    # ── Configuração do sistema ────────────────
    story.append(Paragraph("1. CONFIGURAÇÃO DO SISTEMA", h1_style))
    cfg_data = [
        ["Parâmetro", "Valor", "Cálculo"],
        ["Memória Principal", "64 KB", f"{NUM_FRAMES} frames"],
        ["Memória Virtual",   "1 MB",  f"{NUM_PAGES} páginas"],
        ["Tamanho da Página / Frame", "8 KB", "8 × 1024 = 8192 bytes"],
        ["Bits de página (virtual)", "13 bits", f"log2({PAGE_SIZE}) = 13"],
        ["Bits de página (índice)", "7 bits", f"log2({NUM_PAGES}) = 7"],
        ["Algoritmo de Substituição", "LRU", "Least Recently Used"],
        ["Técnica de Concorrência", "Multithreading (3 threads)", "ProcessThread"],
    ]
    t = Table(cfg_data, colWidths=[6*cm, 4*cm, 6*cm])
    t.setStyle(tbl_style(YELLOW))
    story.append(t)
    story.append(Spacer(1, 0.4*cm))

    # ── Arquitetura ────────────────────────────
    story.append(Paragraph("2. ARQUITETURA DA SOLUÇÃO", h1_style))
    arch_text = (
        "O simulador implementa os seguintes componentes:<br/>"
        "<br/>"
        "<b>VirtualMemory:</b> representa o espaço de endereçamento virtual de 1 MB (128 páginas de 8 KB). "
        "Cada processo possui sua própria instância com dados pseudo-aleatórios determinísticos.<br/>"
        "<br/>"
        "<b>PhysicalMemory:</b> representa a memória principal de 64 KB dividida em 8 frames de 8 KB. "
        "Protegida por mutex para acesso concorrente das threads.<br/>"
        "<br/>"
        "<b>PageTable / PageTableEntry:</b> tabela de páginas por processo com bit de validade (present bit), "
        "número do frame, dirty bit e timestamp LRU.<br/>"
        "<br/>"
        "<b>MMU (Memory Management Unit):</b> realiza a tradução de endereço virtual → físico. "
        "Decompõe o endereço virtual nos campos [número da página | offset] usando 7 + 13 bits respectivamente. "
        "Detecta page faults e aciona o algoritmo LRU quando necessário.<br/>"
        "<br/>"
        "<b>ProcessThread:</b> thread que simula um processo leve gerando acessos aleatórios "
        "ao espaço de endereçamento virtual."
    )
    story.append(Paragraph(arch_text, body_style))
    story.append(Spacer(1, 0.4*cm))

    # ── Tradução de endereços ──────────────────
    story.append(Paragraph("3. TRADUÇÃO DE ENDEREÇOS PELA MMU", h1_style))
    story.append(Paragraph(
        "Endereço Virtual (20 bits para 1 MB):", h2_style))
    addr_data = [
        ["Bits [19..13]", "Bits [12..0]"],
        ["Número da Página (7 bits → 0..127)", "Offset dentro da Página (13 bits → 0..8191)"],
    ]
    t2 = Table(addr_data, colWidths=[8*cm, 8*cm])
    t2.setStyle(tbl_style(CYAN))
    story.append(t2)
    story.append(Spacer(1, 0.2*cm))
    story.append(Paragraph(
        "Endereço Físico (16 bits para 64 KB):", h2_style))
    paddr_data = [
        ["Bits [15..13]", "Bits [12..0]"],
        ["Número do Frame (3 bits → 0..7)", "Offset dentro do Frame (13 bits → 0..8191)"],
    ]
    t3 = Table(paddr_data, colWidths=[8*cm, 8*cm])
    t3.setStyle(tbl_style(CYAN))
    story.append(t3)
    story.append(Spacer(1, 0.3*cm))

    # ── Tabela de páginas por processo ────────
    story.append(Paragraph("4. TABELA DE PÁGINAS (Estado Final)", h1_style))
    for pid, pt in mmu.page_tables.items():
        valid_entries = [(i, pte) for i, pte in enumerate(pt.entries) if pte.valid]
        story.append(Paragraph(f"Processo P{pid}", h2_style))
        if valid_entries:
            rows = [["Página", "Frame", "Válida", "Dirty", "Último Uso"]]
            for pg_num, pte in valid_entries:
                rows.append([
                    str(pg_num),
                    str(pte.frame),
                    "Sim" if pte.valid else "Não",
                    "Sim" if pte.dirty  else "Não",
                    str(pte.last_used),
                ])
            t = Table(rows, colWidths=[3*cm, 3*cm, 3*cm, 3*cm, 4*cm])
            t.setStyle(tbl_style(GREEN, stripe=True))
            story.append(t)
        else:
            story.append(Paragraph("  Nenhuma página carregada.", body_style))
        story.append(Spacer(1, 0.2*cm))

    # ── Memória principal ──────────────────────
    story.append(Paragraph("5. ESTADO DA MEMÓRIA PRINCIPAL (Final)", h1_style))
    pm_rows = [["Frame", "Endereço Físico Inicial", "Processo", "Página", "Byte[0]", "Byte[1]"]]
    for snap in mmu.physical_memory.snapshot():
        fn = snap["frame"]
        c  = snap["content"]
        if c:
            d0 = f"0x{c['data'][0]:02X}"
            d1 = f"0x{c['data'][1]:02X}"
            pm_rows.append([
                str(fn),
                f"0x{fn * PAGE_SIZE:05X}",
                f"P{c['process_id']}",
                str(c["page_num"]),
                d0, d1,
            ])
        else:
            pm_rows.append([str(fn), f"0x{fn * PAGE_SIZE:05X}", "livre", "---", "---", "---"])
    t = Table(pm_rows, colWidths=[2*cm, 4*cm, 2.5*cm, 2.5*cm, 2.5*cm, 2.5*cm])
    t.setStyle(tbl_style(YELLOW))
    story.append(t)
    story.append(Spacer(1, 0.4*cm))

    # ── Resultados por thread ──────────────────
    story.append(Paragraph("6. RESULTADOS DAS THREADS", h1_style))
    for t_obj in threads:
        story.append(Paragraph(f"Processo P{t_obj.process_id}", h2_style))
        if t_obj.results:
            rows = [["#", "Endereço Virtual", "Endereço Físico", "Byte Lido (hex)", "Byte Lido (dec)"]]
            for seq, va, fa, bv in t_obj.results:
                rows.append([
                    str(seq),
                    f"0x{va:08X}",
                    f"0x{fa:08X}",
                    f"0x{bv:02X}",
                    str(bv),
                ])
            tbl = Table(rows, colWidths=[1.5*cm, 4*cm, 4*cm, 4*cm, 3*cm])
            tbl.setStyle(tbl_style(GREEN))
            story.append(tbl)
        story.append(Spacer(1, 0.2*cm))

    # ── Estatísticas ───────────────────────────
    story.append(Paragraph("7. ESTATÍSTICAS DA MMU", h1_style))
    total  = mmu.stats["accesses"]
    faults = mmu.stats["page_faults"]
    rate   = (faults / total * 100) if total else 0
    st_data = [
        ["Métrica", "Valor"],
        ["Acessos Totais",            str(total)],
        ["Faltas de Página",          str(faults)],
        ["Substituições LRU",         str(mmu.stats["evictions"])],
        ["Hits (página presente)",    str(total - faults)],
        ["Taxa de Page Fault",        f"{rate:.1f}%"],
        ["Taxa de Hit",               f"{100 - rate:.1f}%"],
    ]
    t = Table(st_data, colWidths=[8*cm, 8*cm])
    t.setStyle(tbl_style(RED))
    story.append(t)
    story.append(Spacer(1, 0.4*cm))

    # ── Log da MMU (parcial) ───────────────────
    story.append(PageBreak())
    story.append(Paragraph("8. LOG DE EXECUÇÃO DA MMU", h1_style))
    story.append(Paragraph(
        f"Total de eventos registrados: {len(mmu.log)}", body_style))
    story.append(Spacer(1, 0.2*cm))

    for line in mmu.log:
        safe = line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        story.append(Paragraph(safe, mono_style))

    doc.build(story)
    print(f"\n[PDF] Relatório salvo em: {output_path}")


# ──────────────────────────────────────────────
#  ENTRY POINT
# ──────────────────────────────────────────────
if __name__ == "__main__":
    mmu, threads = run_simulation()
    generate_pdf_report(mmu, threads, "/home/claude/relatorio_simulador.pdf")
