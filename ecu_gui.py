import threading
import time
import math
import random
from dataclasses import dataclass, field
from collections import deque
import tkinter as tk
from tkinter import ttk, font as tkfont


# ══════════════════════════════════════════════════════════
#  PALETA DE CORES
# ══════════════════════════════════════════════════════════
BG         = "#0D1117"
BG2        = "#161B22"
BG3        = "#1F2937"
BORDER     = "#30363D"
TEXT       = "#E6EDF3"
TEXT_DIM   = "#6E7681"
CYAN       = "#00B4D8"
GREEN      = "#00C897"
ORANGE     = "#FF6B35"
RED        = "#FF4444"
BLUE       = "#1565C0"
PURPLE     = "#A371F7"
YELLOW     = "#FFA500"
WHITE      = "#FFFFFF"


# ══════════════════════════════════════════════════════════
#  MAPA DE INJEÇÃO — tabela 3D (ROM simulada)
# ══════════════════════════════════════════════════════════
RPM_AXIS = [600, 1000, 1500, 2000, 3000, 4000, 5000, 6000]
MAP_AXIS = [20,  30,   40,   55,   70,   85,   100]

FUEL_MAP = [
    [1200, 1400, 1600, 1900, 2200, 2500, 2800],
    [1100, 1300, 1500, 1800, 2100, 2400, 2700],
    [1050, 1250, 1450, 1750, 2050, 2350, 2650],
    [1000, 1200, 1400, 1700, 2000, 2300, 2600],
    [ 950, 1150, 1380, 1680, 1980, 2280, 2580],
    [ 920, 1120, 1350, 1650, 1950, 2250, 2550],
    [ 900, 1100, 1330, 1630, 1930, 2230, 2530],
    [ 880, 1080, 1310, 1610, 1910, 2210, 2510],
]

def lookup_fuel_map(rpm: float, kpa: float) -> float:
    """Interpolação bilinear no mapa de combustível."""
    rpm = max(RPM_AXIS[0], min(RPM_AXIS[-1], rpm))
    kpa = max(MAP_AXIS[0], min(MAP_AXIS[-1], kpa))

    ri = next((i for i, v in enumerate(RPM_AXIS) if v >= rpm), len(RPM_AXIS) - 1)
    mi = next((i for i, v in enumerate(MAP_AXIS) if v >= kpa), len(MAP_AXIS) - 1)
    ri = max(1, ri)
    mi = max(1, mi)

    r0, r1 = RPM_AXIS[ri - 1], RPM_AXIS[ri]
    m0, m1 = MAP_AXIS[mi - 1], MAP_AXIS[mi]
    tr = (rpm - r0) / (r1 - r0)
    tm = (kpa - m0) / (m1 - m0)

    v00 = FUEL_MAP[ri - 1][mi - 1]
    v10 = FUEL_MAP[ri][mi - 1]
    v01 = FUEL_MAP[ri - 1][mi]
    v11 = FUEL_MAP[ri][mi]

    return v00*(1-tr)*(1-tm) + v10*tr*(1-tm) + v01*(1-tr)*tm + v11*tr*tm


# ══════════════════════════════════════════════════════════
#  ESTADO COMPARTILHADO DA ECU
# ══════════════════════════════════════════════════════════
@dataclass
class ECUState:
    rpm:                float = 800.0
    map_kpa:            float = 45.0
    tps:                float = 0.0
    coolant_temp:       float = 85.0
    lambda_o2:          float = 1.0
    injection_pulse_us: float = 0.0
    ignition_advance:   float = 10.0
    fuel_trim:          float = 0.0
    interrupt_count:    int   = 0
    task_cycles:        dict  = field(default_factory=dict)
    task_log:           deque = field(default_factory=lambda: deque(maxlen=100))
    lock:               threading.Lock = field(default_factory=threading.Lock)
    running:            bool  = True
    scenario:           str   = "idle"
    throttle_target:    float = 0.0
    manual_mode:        bool  = False   # True quando usuário segura W/↑
    throttle_pct:       float = 0.0    # 0-100 % — posição do acelerador manual


# ══════════════════════════════════════════════════════════
#  TAREFAS RTOS
# ══════════════════════════════════════════════════════════
def task_rpm_sensor(state: ECUState):
    """PRIORIDADE: ALTA | PERÍODO: 10 ms"""
    PERIOD = 0.010
    while state.running:
        t0 = time.perf_counter()
        with state.lock:
            rpm      = state.rpm
            scenario = state.scenario
            manual   = state.manual_mode
            throttle = state.throttle_pct

        if manual:
            # RPM sobe/cai proporcional ao acelerador
            target_rpm = 750 + (throttle / 100) * 5250  # 750–6000
            diff = target_rpm - rpm
            new_rpm = rpm + diff * 0.12 + random.uniform(-10, 10)
            new_rpm = max(700, min(6000, new_rpm))
        elif scenario == "acceleration":
            new_rpm = min(rpm + random.uniform(40, 80), 6000)
        elif scenario == "deceleration":
            new_rpm = max(rpm - random.uniform(30, 60), 750)
        elif scenario == "cruise":
            new_rpm = max(1800, min(3500, rpm + random.uniform(-15, 15)))
        else:
            new_rpm = max(750, min(950, rpm + random.uniform(-20, 20)))

        with state.lock:
            state.rpm = new_rpm
            state.interrupt_count += 1
            state.task_cycles["RPM Sensor"] = state.task_cycles.get("RPM Sensor", 0) + 1
            state.task_log.append(f"T-RPM    {new_rpm:6.0f} rpm  |  IRQ #{state.interrupt_count}")

        time.sleep(max(0, PERIOD - (time.perf_counter() - t0)))


def task_map_sensor(state: ECUState):
    """PRIORIDADE: ALTA | PERÍODO: 20 ms"""
    PERIOD = 0.020
    while state.running:
        t0 = time.perf_counter()
        with state.lock:
            kpa      = state.map_kpa
            scenario = state.scenario
            manual   = state.manual_mode
            throttle = state.throttle_pct

        if manual:
            # MAP proporcional ao acelerador: 25 kPa (vácuo) → 100 kPa (plena carga)
            target_kpa = 25 + (throttle / 100) * 75
            diff = target_kpa - kpa
            new_kpa = kpa + diff * 0.15 + random.uniform(-1, 1)
            new_kpa = max(20, min(100, new_kpa))
        elif scenario == "acceleration":
            new_kpa = min(kpa + random.uniform(2, 5), 100)
        elif scenario == "deceleration":
            new_kpa = max(20, min(60, kpa - random.uniform(3, 6)))
        elif scenario == "cruise":
            new_kpa = max(55, min(75, kpa + random.uniform(-2, 2)))
        else:
            new_kpa = max(35, min(50, kpa + random.uniform(-1, 1)))

        with state.lock:
            state.map_kpa = new_kpa
            state.task_cycles["MAP Sensor"] = state.task_cycles.get("MAP Sensor", 0) + 1
            state.task_log.append(f"T-MAP    {new_kpa:5.1f} kPa")

        time.sleep(max(0, PERIOD - (time.perf_counter() - t0)))


def task_injection_pulse(state: ECUState):
    """PRIORIDADE: CRÍTICA | PERÍODO: 5 ms"""
    PERIOD = 0.005
    while state.running:
        t0 = time.perf_counter()
        with state.lock:
            rpm  = state.rpm
            kpa  = state.map_kpa
            trim = state.fuel_trim
            temp = state.coolant_temp

        base_pulse  = lookup_fuel_map(rpm, kpa)
        cold_factor = max(1.0, (90 - temp) * 0.01 + 1.0) if temp < 90 else 1.0
        pulse       = base_pulse * cold_factor * (1 + trim / 100)

        with state.lock:
            state.injection_pulse_us = pulse
            state.task_cycles["Pulso Injeção"] = state.task_cycles.get("Pulso Injeção", 0) + 1
            state.task_log.append(f"T-INJ    {pulse:.0f} µs  (base {base_pulse:.0f})")

        time.sleep(max(0, PERIOD - (time.perf_counter() - t0)))


def task_lambda_feedback(state: ECUState):
    """PRIORIDADE: MÉDIA | PERÍODO: 100 ms"""
    PERIOD = 0.100
    while state.running:
        t0 = time.perf_counter()
        with state.lock:
            pulse = state.injection_pulse_us
            trim  = state.fuel_trim

        noise      = random.uniform(-0.05, 0.05)
        raw_lambda = 1.0 - (pulse - 1700) / 8000 + noise
        raw_lambda = max(0.85, min(1.15, raw_lambda))
        error      = 1.0 - raw_lambda
        new_trim   = max(-25, min(25, trim + error * 2.0))

        with state.lock:
            state.lambda_o2  = raw_lambda
            state.fuel_trim  = new_trim
            state.task_cycles["Lambda O2"] = state.task_cycles.get("Lambda O2", 0) + 1
            state.task_log.append(f"T-O2     λ={raw_lambda:.3f}  trim={new_trim:+.1f}%")

        time.sleep(max(0, PERIOD - (time.perf_counter() - t0)))


def task_scenario_controller(state: ECUState):
    """PRIORIDADE: BAIXA | controla cenários automaticamente, exceto quando manual ativo"""
    scenarios = [
        ("idle",         8,  "Marcha lenta"),
        ("acceleration", 6,  "Aceleração"),
        ("cruise",       8,  "Cruzeiro"),
        ("deceleration", 5,  "Desaceleração"),
        ("idle",         5,  "Retorno à marcha lenta"),
    ]
    while state.running:
        for name, duration, label in scenarios:
            if not state.running:
                break
            elapsed = 0.0
            step = 0.1
            with state.lock:
                if not state.manual_mode:
                    state.scenario = name
                    state.task_log.append(f"──── Auto: {label} ────")
            while elapsed < duration and state.running:
                time.sleep(step)
                elapsed += step
                with state.lock:
                    if state.manual_mode:
                        elapsed = 0  # pausa ciclo automático enquanto manual ativo



# ══════════════════════════════════════════════════════════
#  INTERFACE GRÁFICA — TKINTER
# ══════════════════════════════════════════════════════════
class ECUApp(tk.Tk):
    def __init__(self, state: ECUState):
        super().__init__()
        self.state = state
        self.start_time = time.time()

        self.title("ECU Simulator — Sistemas Operacionais")
        self.configure(bg=BG)
        self.geometry("1100x720")
        self.minsize(900, 600)
        self.resizable(True, True)

        # Histórico de gráfico
        self.MAX_HIST = 120
        self.rpm_hist    = deque([800.0] * self.MAX_HIST, maxlen=self.MAX_HIST)
        self.pulse_hist  = deque([1200.0] * self.MAX_HIST, maxlen=self.MAX_HIST)
        self.lambda_hist = deque([1.0] * self.MAX_HIST, maxlen=self.MAX_HIST)

        self._build_ui()
        self._bind_keys()
        self._refresh()

    def _bind_keys(self):
        """Registra eventos de teclado para controle manual do acelerador."""
        self._keys_held = set()

        self.bind("<KeyPress-w>",      self._key_press)
        self.bind("<KeyPress-W>",      self._key_press)
        self.bind("<KeyPress-Up>",     self._key_press)
        self.bind("<KeyPress-s>",      self._key_press)
        self.bind("<KeyPress-S>",      self._key_press)
        self.bind("<KeyPress-Down>",   self._key_press)
        self.bind("<KeyRelease-w>",    self._key_release)
        self.bind("<KeyRelease-W>",    self._key_release)
        self.bind("<KeyRelease-Up>",   self._key_release)
        self.bind("<KeyRelease-s>",    self._key_release)
        self.bind("<KeyRelease-S>",    self._key_release)
        self.bind("<KeyRelease-Down>", self._key_release)

        # Tick a cada 50 ms para suavizar o acelerador
        self._throttle_tick()

    def _key_press(self, event):
        self._keys_held.add(event.keysym.lower())

    def _key_release(self, event):
        self._keys_held.discard(event.keysym.lower())

    def _throttle_tick(self):
        """Atualiza o acelerador suavemente enquanto teclas estão pressionadas."""
        accel_keys = {"w", "up"}
        decel_keys = {"s", "down"}

        pressing_accel = bool(self._keys_held & accel_keys)
        pressing_decel = bool(self._keys_held & decel_keys)

        with self.state.lock:
            thr = self.state.throttle_pct

            if pressing_accel:
                thr = min(100, thr + 4)          # sobe 4% por tick
            elif pressing_decel:
                thr = max(0, thr - 6)             # freia mais rápido
            else:
                thr = max(0, thr - 2)             # retorno suave ao idle

            self.state.throttle_pct = thr
            is_manual = pressing_accel or pressing_decel or thr > 2

            if is_manual != self.state.manual_mode:
                self.state.manual_mode = is_manual
                if is_manual:
                    self.state.task_log.append("──── MANUAL: acelerador ativo ────")
                else:
                    self.state.task_log.append("──── AUTO: retomando ciclo automático ────")

            # Atualiza pedal visual
            if hasattr(self, "pedal_canvas"):
                self._draw_pedal(thr)

        self.after(50, self._throttle_tick)

    def _draw_pedal(self, pct):
        """Desenha o pedal de acelerador no canvas."""
        c = self.pedal_canvas
        c.delete("all")
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 2 or h < 2:
            return

        # Fundo
        c.create_rectangle(0, 0, w, h, fill=BG3, outline="")

        # Barra de progresso vertical (de baixo pra cima)
        filled_h = int((pct / 100) * h)
        if filled_h > 0:
            color = GREEN if pct < 60 else YELLOW if pct < 85 else RED
            c.create_rectangle(4, h - filled_h, w - 4, h, fill=color, outline="")

        # Texto %
        c.create_text(w // 2, h // 2 - 6, text=f"{pct:.0f}%",
                      fill=WHITE, font=("Helvetica", 9, "bold"))

    # ── Construção da UI ─────────────────────────────────
    def _build_ui(self):
        # Título
        hdr = tk.Frame(self, bg=BG, pady=8)
        hdr.pack(fill="x", padx=16)
        tk.Label(hdr, text="⚙  ECU Simulator", bg=BG, fg=WHITE,
                 font=("Helvetica", 18, "bold")).pack(side="left")
        self.lbl_scenario = tk.Label(hdr, text="Cenário: IDLE", bg=BG,
                                     fg=CYAN, font=("Helvetica", 13))
        self.lbl_scenario.pack(side="left", padx=20)
        self.lbl_time = tk.Label(hdr, text="t = 0.0 s", bg=BG,
                                 fg=TEXT_DIM, font=("Helvetica", 11))
        self.lbl_time.pack(side="right")

        sep = tk.Frame(self, bg=BORDER, height=1)
        sep.pack(fill="x")

        # Painel de controle manual
        ctrl = tk.Frame(self, bg=BG2, pady=6)
        ctrl.pack(fill="x", padx=12, pady=(6, 0))

        tk.Label(ctrl, text="🎮  Controle Manual:", bg=BG2, fg=TEXT_DIM,
                 font=("Helvetica", 10)).pack(side="left", padx=(8, 12))

        # Pedal visual
        pedal_frame = tk.Frame(ctrl, bg=BG2)
        pedal_frame.pack(side="left", padx=(0, 18))
        tk.Label(pedal_frame, text="ACELERADOR", bg=BG2, fg=TEXT_DIM,
                 font=("Helvetica", 8)).pack()
        self.pedal_canvas = tk.Canvas(pedal_frame, width=50, height=40,
                                      bg=BG3, bd=0, highlightthickness=1,
                                      highlightbackground=BORDER)
        self.pedal_canvas.pack()

        # Teclas de atalho
        keys = [
            ("W / ↑", "Acelerar", GREEN),
            ("S / ↓", "Frear/Soltar", YELLOW),
        ]
        for key, desc, color in keys:
            kb = tk.Frame(ctrl, bg=BG3, padx=8, pady=4,
                          highlightthickness=1, highlightbackground=BORDER)
            kb.pack(side="left", padx=6)
            tk.Label(kb, text=key, bg=BG3, fg=color,
                     font=("Helvetica", 11, "bold")).pack()
            tk.Label(kb, text=desc, bg=BG3, fg=TEXT_DIM,
                     font=("Helvetica", 8)).pack()

        # Indicador de modo
        self.lbl_mode = tk.Label(ctrl, text="● AUTO", bg=BG2,
                                 fg=TEXT_DIM, font=("Helvetica", 10, "bold"))
        self.lbl_mode.pack(side="right", padx=12)

        tk.Frame(self, bg=BORDER, height=1).pack(fill="x", pady=(6, 0))

        # Corpo principal — duas colunas
        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=12, pady=10)
        body.columnconfigure(0, weight=2)
        body.columnconfigure(1, weight=3)
        body.rowconfigure(0, weight=1)

        left  = tk.Frame(body, bg=BG)
        right = tk.Frame(body, bg=BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        right.grid(row=0, column=1, sticky="nsew")

        self._build_sensors(left)
        self._build_scheduler(left)
        self._build_charts(right)
        self._build_log(right)

    def _card(self, parent, title, title_color=CYAN):
        frame = tk.Frame(parent, bg=BG2, bd=0, highlightthickness=1,
                         highlightbackground=BORDER)
        frame.pack(fill="x", pady=(0, 8))
        tk.Label(frame, text=title, bg=BG2, fg=title_color,
                 font=("Helvetica", 11, "bold"), anchor="w",
                 padx=10, pady=6).pack(fill="x")
        tk.Frame(frame, bg=BORDER, height=1).pack(fill="x")
        inner = tk.Frame(frame, bg=BG2, padx=10, pady=8)
        inner.pack(fill="both", expand=True)
        return inner

    # ── Painel de sensores ────────────────────────────────
    def _build_sensors(self, parent):
        inner = self._card(parent, "Sensores & Saídas", CYAN)

        self.sensor_rows = {}
        sensors = [
            ("RPM",             "rpm",                "rpm",  ORANGE),
            ("MAP (pressão)",   "map_kpa",            "kPa",  CYAN),
            ("Lambda O2 (λ)",   "lambda_o2",          "",     GREEN),
            ("Pulso injeção",   "injection_pulse_us", "µs",   GREEN),
            ("Fuel Trim",       "fuel_trim",          "%",    YELLOW),
            ("Temp. motor",     "coolant_temp",       "°C",   TEXT_DIM),
            ("IRQ count",       "interrupt_count",    "",     PURPLE),
        ]

        for label, attr, unit, color in sensors:
            row = tk.Frame(inner, bg=BG2)
            row.pack(fill="x", pady=2)

            tk.Label(row, text=label, bg=BG2, fg=TEXT_DIM,
                     font=("Helvetica", 10), width=18, anchor="w").pack(side="left")

            bar_canvas = tk.Canvas(row, bg=BG3, width=90, height=12,
                                   bd=0, highlightthickness=0)
            bar_canvas.pack(side="left", padx=(0, 6))

            lbl_val = tk.Label(row, text="—", bg=BG2, fg=color,
                               font=("Helvetica", 10, "bold"), width=12, anchor="e")
            lbl_val.pack(side="left")

            self.sensor_rows[attr] = (bar_canvas, lbl_val, unit, color)

    def _draw_bar(self, canvas, fraction, color):
        canvas.delete("all")
        w = 90
        h = 12
        filled = int(max(0, min(1, fraction)) * w)
        canvas.create_rectangle(0, 0, filled, h, fill=color, outline="")

    # ── Escalonador ──────────────────────────────────────
    def _build_scheduler(self, parent):
        inner = self._card(parent, "Escalonador de Tarefas (RTOS)", ORANGE)

        headers = ["Tarefa", "Prior.", "Período", "Ciclos", "CPU %"]
        widths  = [14, 8, 8, 7, 10]
        for col, (h, w) in enumerate(zip(headers, widths)):
            tk.Label(inner, text=h, bg=BG2, fg=TEXT_DIM,
                     font=("Helvetica", 9), width=w, anchor="w").grid(
                row=0, column=col, padx=2, pady=(0, 4), sticky="w")

        self.sched_rows = {}
        tasks = [
            ("Pulso Injeção", "CRÍTICA", "5 ms",   RED),
            ("RPM Sensor",    "ALTA",    "10 ms",  ORANGE),
            ("MAP Sensor",    "ALTA",    "20 ms",  ORANGE),
            ("Lambda O2",     "MÉDIA",   "100 ms", CYAN),
        ]
        for row_i, (name, prio, period, color) in enumerate(tasks, start=1):
            tk.Label(inner, text=name, bg=BG2, fg=color,
                     font=("Helvetica", 9, "bold"), width=14, anchor="w").grid(
                row=row_i, column=0, padx=2, pady=1, sticky="w")
            tk.Label(inner, text=prio, bg=BG2, fg=color,
                     font=("Helvetica", 9), width=8, anchor="w").grid(
                row=row_i, column=1, padx=2, pady=1, sticky="w")
            tk.Label(inner, text=period, bg=BG2, fg=TEXT_DIM,
                     font=("Helvetica", 9), width=8, anchor="w").grid(
                row=row_i, column=2, padx=2, pady=1, sticky="w")

            lbl_cycles = tk.Label(inner, text="0", bg=BG2, fg=TEXT,
                                  font=("Helvetica", 9), width=7, anchor="w")
            lbl_cycles.grid(row=row_i, column=3, padx=2, pady=1, sticky="w")

            lbl_cpu = tk.Label(inner, text="0%", bg=BG2, fg=color,
                               font=("Helvetica", 9, "bold"), width=10, anchor="w")
            lbl_cpu.grid(row=row_i, column=4, padx=2, pady=1, sticky="w")

            self.sched_rows[name] = (lbl_cycles, lbl_cpu, color)

    # ── Gráficos canvas ───────────────────────────────────
    def _build_charts(self, parent):
        charts_frame = tk.Frame(parent, bg=BG)
        charts_frame.pack(fill="both", expand=True)

        self.charts = []

        chart_defs = [
            ("RPM",              self.rpm_hist,    0,    6000, ORANGE, "rpm"),
            ("Pulso de injeção", self.pulse_hist,  800,  3000, GREEN,  "µs"),
            ("Lambda O2 (λ)",    self.lambda_hist, 0.85, 1.15, CYAN,   "λ"),
        ]

        for i, (title, hist, ymin, ymax, color, unit) in enumerate(chart_defs):
            frame = tk.Frame(charts_frame, bg=BG2, bd=0,
                             highlightthickness=1, highlightbackground=BORDER)
            frame.pack(fill="both", expand=True, pady=(0, 6))

            hdr = tk.Frame(frame, bg=BG2)
            hdr.pack(fill="x", padx=8, pady=(6, 2))
            tk.Label(hdr, text=title, bg=BG2, fg=color,
                     font=("Helvetica", 10, "bold")).pack(side="left")
            lbl_cur = tk.Label(hdr, text="—", bg=BG2, fg=color,
                               font=("Helvetica", 10, "bold"))
            lbl_cur.pack(side="right")

            canvas = tk.Canvas(frame, bg=BG3, bd=0, highlightthickness=0, height=100)
            canvas.pack(fill="both", expand=True, padx=6, pady=(0, 6))

            self.charts.append((canvas, hist, ymin, ymax, color, lbl_cur, unit))

            # Linha de referência para lambda
            if title == "Lambda O2 (λ)":
                canvas._lambda_line = True

    def _draw_chart(self, canvas, hist, ymin, ymax, color, has_ref=False):
        canvas.delete("all")
        w = canvas.winfo_width()
        h = canvas.winfo_height()
        if w < 2 or h < 2:
            return

        # Linhas de grade
        for frac in [0.25, 0.5, 0.75]:
            y = int(h * frac)
            canvas.create_line(0, y, w, y, fill=BORDER, width=1)

        # Linha de referência λ = 1.0
        if has_ref:
            ref_y = int(h - (1.0 - ymin) / (ymax - ymin) * h)
            canvas.create_line(0, ref_y, w, ref_y, fill=GREEN, width=1, dash=(4, 4))

        # Curva
        vals = list(hist)
        n = len(vals)
        if n < 2:
            return

        points = []
        for i, v in enumerate(vals):
            x = int(i / (n - 1) * w)
            y = int(h - (v - ymin) / (ymax - ymin) * h)
            y = max(0, min(h, y))
            points.extend([x, y])

        if len(points) >= 4:
            canvas.create_line(*points, fill=color, width=2, smooth=True)

        # Ponto atual
        last_x = int((n - 1) / (n - 1) * w)
        last_y = int(h - (vals[-1] - ymin) / (ymax - ymin) * h)
        last_y = max(0, min(h, last_y))
        canvas.create_oval(last_x - 4, last_y - 4, last_x + 4, last_y + 4,
                           fill=color, outline=BG3)

    # ── Log de eventos ────────────────────────────────────
    def _build_log(self, parent):
        frame = tk.Frame(parent, bg=BG2, bd=0,
                         highlightthickness=1, highlightbackground=BORDER)
        frame.pack(fill="x", pady=(0, 0))

        tk.Label(frame, text="Log de Eventos", bg=BG2, fg=TEXT_DIM,
                 font=("Helvetica", 10, "bold"), padx=10, pady=6,
                 anchor="w").pack(fill="x")
        tk.Frame(frame, bg=BORDER, height=1).pack(fill="x")

        log_inner = tk.Frame(frame, bg=BG2, height=110)
        log_inner.pack(fill="x")
        log_inner.pack_propagate(False)

        self.log_text = tk.Text(log_inner, bg=BG2, fg=TEXT_DIM,
                                font=("Courier", 9), bd=0,
                                highlightthickness=0,
                                state="disabled", wrap="none",
                                insertbackground=WHITE)
        scrollbar = tk.Scrollbar(log_inner, command=self.log_text.yview,
                                 bg=BG3, troughcolor=BG3)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.log_text.pack(fill="both", expand=True, padx=4, pady=4)

        self._log_seen = 0

    # ── Loop de atualização ───────────────────────────────
    def _refresh(self):
        if not self.state.running:
            return

        with self.state.lock:
            rpm    = self.state.rpm
            kpa    = self.state.map_kpa
            pulse  = self.state.injection_pulse_us
            lam    = self.state.lambda_o2
            trim   = self.state.fuel_trim
            temp   = self.state.coolant_temp
            irq    = self.state.interrupt_count
            cycles = dict(self.state.task_cycles)
            log    = list(self.state.task_log)
            scenario    = self.state.scenario
            manual_mode = self.state.manual_mode
            throttle_pct = self.state.throttle_pct

        elapsed = time.time() - self.start_time

        # Adiciona ao histórico de gráficos
        self.rpm_hist.append(rpm)
        self.pulse_hist.append(pulse)
        self.lambda_hist.append(lam)

        # Atualiza tempo e cenário
        self.lbl_time.config(text=f"t = {elapsed:.1f} s")
        scenario_labels = {
            "idle": ("MARCHA LENTA", TEXT_DIM),
            "acceleration": ("ACELERAÇÃO", GREEN),
            "cruise": ("CRUZEIRO", CYAN),
            "deceleration": ("DESACELERAÇÃO", YELLOW),
        }
        if manual_mode:
            slabel = f"MANUAL  {throttle_pct:.0f}%"
            scolor = ORANGE
        else:
            slabel, scolor = scenario_labels.get(scenario, (scenario.upper(), TEXT))
        self.lbl_scenario.config(text=f"Cenário: {slabel}", fg=scolor)

        # Indicador de modo
        if manual_mode:
            self.lbl_mode.config(text="● MANUAL", fg=ORANGE)
        else:
            self.lbl_mode.config(text="● AUTO", fg=TEXT_DIM)

        # Atualiza sensores
        sensor_vals = {
            "rpm":                (rpm,    0,    6000,  f"{rpm:.0f} rpm"),
            "map_kpa":            (kpa,    20,   100,   f"{kpa:.1f} kPa"),
            "lambda_o2":          (lam,    0.85, 1.15,  f"λ = {lam:.3f}"),
            "injection_pulse_us": (pulse,  800,  3000,  f"{pulse:.0f} µs"),
            "fuel_trim":          (trim,  -25,   25,    f"{trim:+.1f} %"),
            "coolant_temp":       (temp,   60,   120,   f"{temp:.0f} °C"),
            "interrupt_count":    (irq,    0,    1,     str(irq)),
        }

        for attr, (val, vmin, vmax, display) in sensor_vals.items():
            if attr not in self.sensor_rows:
                continue
            bar_canvas, lbl_val, unit, color = self.sensor_rows[attr]
            lbl_val.config(text=display)
            if attr != "interrupt_count":
                frac = (val - vmin) / (vmax - vmin)
                # Cor dinâmica para lambda
                if attr == "lambda_o2":
                    bar_color = GREEN if 0.97 <= val <= 1.03 else YELLOW if 0.93 <= val <= 1.07 else RED
                else:
                    bar_color = color
                self._draw_bar(bar_canvas, frac, bar_color)

        # Atualiza escalonador
        total = sum(cycles.values()) or 1
        for name, (lbl_c, lbl_cpu, color) in self.sched_rows.items():
            c = cycles.get(name, 0)
            pct = (c / total) * 100
            lbl_c.config(text=str(c))
            lbl_cpu.config(text=f"{pct:.1f}%")

        # Atualiza gráficos
        for canvas, hist, ymin, ymax, color, lbl_cur, unit in self.charts:
            has_ref = hasattr(canvas, "_lambda_line")
            self._draw_chart(canvas, hist, ymin, ymax, color, has_ref)
            cur_val = list(hist)[-1]
            if unit == "λ":
                lbl_cur.config(text=f"λ = {cur_val:.3f}")
            elif unit == "µs":
                lbl_cur.config(text=f"{cur_val:.0f} µs")
            else:
                lbl_cur.config(text=f"{cur_val:.0f} {unit}")

        # Atualiza log
        new_entries = log[self._log_seen:]
        if new_entries:
            self.log_text.config(state="normal")
            for entry in new_entries:
                # Colorir por prefixo
                tag = "default"
                if "T-INJ" in entry:
                    tag = "inj"
                elif "T-RPM" in entry:
                    tag = "rpm"
                elif "T-O2" in entry:
                    tag = "o2"
                elif "T-MAP" in entry:
                    tag = "map"
                elif "Cenário" in entry:
                    tag = "scenario"

                self.log_text.insert("end", entry + "\n", tag)
            self.log_text.tag_config("inj",      foreground=GREEN)
            self.log_text.tag_config("rpm",       foreground=ORANGE)
            self.log_text.tag_config("o2",        foreground=PURPLE)
            self.log_text.tag_config("map",       foreground=CYAN)
            self.log_text.tag_config("scenario",  foreground=WHITE)
            self.log_text.tag_config("default",   foreground=TEXT_DIM)
            self.log_text.see("end")
            self.log_text.config(state="disabled")
            self._log_seen = len(log)

        # Agenda próxima atualização (100 ms = 10 fps)
        self.after(100, self._refresh)

    def on_close(self):
        self.state.running = False
        time.sleep(0.2)
        self.destroy()


# ══════════════════════════════════════════════════════════
#  PONTO DE ENTRADA
# ══════════════════════════════════════════════════════════
def main():
    state = ECUState()

    threads = [
        threading.Thread(target=task_rpm_sensor,          args=(state,), daemon=True, name="T-RPM"),
        threading.Thread(target=task_map_sensor,          args=(state,), daemon=True, name="T-MAP"),
        threading.Thread(target=task_injection_pulse,     args=(state,), daemon=True, name="T-INJ"),
        threading.Thread(target=task_lambda_feedback,     args=(state,), daemon=True, name="T-O2"),
        threading.Thread(target=task_scenario_controller, args=(state,), daemon=True, name="T-CTRL"),
    ]
    for t in threads:
        t.start()

    app = ECUApp(state)
    app.protocol("WM_DELETE_WINDOW", app.on_close)
    app.mainloop()


if __name__ == "__main__":
    main()
