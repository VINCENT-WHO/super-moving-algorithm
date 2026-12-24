"""RoboMaster A 板 · 机械臂和底盘手动调试窗口。"""
import csv
from datetime import datetime
from pathlib import Path
from queue import Queue, Empty
from threading import Thread, Event
from time import monotonic
import tkinter as tk
from tkinter import ttk
from serial.tools.list_ports import comports

from motion_link import (Controller, Cancelled, CHASSIS, LIMIT, connect, make_plan,
                         number, fmt, PULSES, COUNTS, AXIS_RPM)

DATA = Path(__file__).resolve().parent / "measurements" / "arm_travel.csv"
BG, PANEL, WELL, BORDER = "#0d1723", "#172637", "#101d2c", "#34485c"
FG, FAINT, MINT, AMBER, RED = "#ecf4fc", "#a8bdd0", "#56e0c4", "#ffcf81", "#ff797a"
FONT = "Microsoft YaHei UI"
MODES = {
    "x": ("伸缩 X", "＋ 正转", "− 反转", "电机圈数", "圈", "0.02", ("0.02","0.1","0.5","1","5"),
          "X 前后伸缩。正反与实际伸缩方向请先用小步确认。"),
    "z": ("升降 Z", "＋ 上升", "− 下降", "电机圈数", "圈", "0.02", ("0.02","0.25","0.5","1","5"),
          "正负按原手柄定义。若在最上端，先确认下降方向，禁止继续上顶。"),
    "yaw": ("相对 Yaw", "＋ 正转", "− 反转", "相对角度", "°", "1", ("0.5","1","3","5","10"),
            "一次发出相对角度目标。相对启动姿态累计限幅 ±180°。"),
    "absolute": ("绝对 Yaw", "＋ 正角", "− 负角", "固定零点目标", "°", "0", ("0","1","5","10","20"),
                 "目标为固定零点 ±30°。当前角度超出 ±32° 时固件拒绝。"),
    "grip": ("夹爪", "张开", "闭合", "", "", "", (), "只有舵机命令回读。张开可能释放物块，闭合前移开手指。"),
    "forward": ("前后", "前进", "后退", "直线距离", "cm", "5", ("1","5","10","20","50"),
                "车头方向为正。距离 0.5 至 200 cm，首次请选低速短距离。"),
    "side": ("横移", "向右", "向左", "横移距离", "cm", "5", ("1","5","10","20","50"),
             "以车头为前方，向右为正。请预留横向空间，注意轮胎打滑。"),
    "turn": ("转向", "顺时针", "逆时针", "原地相对转角", "°", "5", ("2","5","15","45","90"),
             "俯视顺时针为正。允许 2 至 90°，IMU 回报的角度正方向相反。"),
}


class Worker(Thread):
    """串口只在本线程读写。停止优先于普通请求，不堆积下一次动作。"""
    def __init__(self, port, events, opener=connect):
        super().__init__(daemon=True)
        self.port, self.events, self.opener = port, events, opener
        self.commands = Queue(maxsize=1)
        self.stop_signal = Event()
        self.closing = Event()

    def send(self, kind, value):
        self.events.put((kind, value))

    def run(self):
        try:
            with self.opener(self.port) as link:
                ctl = Controller(link, self.send, self.stop_signal)
                self.send("sync", ctl.snapshot())
                while True:
                    if self.stop_signal.is_set():
                        self.stop_signal.clear()
                        try:
                            self.commands.get_nowait()
                        except Empty:
                            pass
                        self.send("stopped", ctl.stop())
                    if self.closing.is_set():
                        break
                    try:
                        task = self.commands.get(timeout=.04)
                    except Empty:
                        continue
                    if self.stop_signal.is_set() or self.closing.is_set():
                        continue
                    try:
                        if task == "query":
                            self.send("sync", ctl.snapshot())
                        else:
                            result = ctl.execute(task)
                            self.send("done", (task,result))
                    except Cancelled:
                        continue
                    except Exception as error:
                        self.send("log", "异常  " + str(error))
                        if ctl.in_motion:
                            try:
                                self.send("log", ctl.stop())
                            except Exception as failure:
                                raise RuntimeError(f"停止未确认，请现场停机！{failure}") from error
                        self.send("failed", str(error))
        except Exception as error:
            self.send("offline", str(error))
        finally:
            self.send("closed", None)


def save_record(record, distance, path=DATA):
    when, axis, goal, actual = record
    mm = float(number(distance,.001,5000))
    if not actual or not goal or actual*goal <= 0:
        raise ValueError("反馈无效，请重新测量")
    path.parent.mkdir(exist_ok=True,parents=True)
    header = not path.exists() or path.stat().st_size==0
    with path.open("a", encoding="utf-8-sig",newline="") as f:
        w=csv.writer(f)
        if header:
            w.writerow(["动作完成时间","轴","指令圈数","反馈圈数","实测位移绝对值_mm","每反馈圈_mm","每指令圈_mm"])
        w.writerow([when,axis.upper(),fmt(goal),round(actual,6),mm,round(mm/abs(actual),5),round(mm/abs(goal),5)])
    return mm/abs(actual)


class Panel:
    def __init__(self, root, opener=connect):
        self.root, self.opener = root, opener
        self.events=Queue()
        self.worker=None
        self.linked=self.busy=self.quitting=self.stopping=False
        self.active=None
        self.continuous=None
        self.record=None
        self.mode="x"
        self.sign=1
        self.armed=tk.BooleanVar(value=False)
        self.amount=tk.StringVar(value="0.02")
        self.speed=tk.StringVar(value="30")
        self.port=tk.StringVar()
        self.distance=tk.StringVar()
        self.mode_buttons={}
        root.title("智能搬运  /  A 板运动调试")
        root.geometry("1140x802")
        root.minsize(1040,752)
        root.configure(bg=BG)
        root.option_add("*Font",(FONT,10))
        root.option_add("*TCombobox*Listbox.font",(FONT,10))
        root.protocol("WM_DELETE_WINDOW",self.close)
        root.bind_all("<Escape>",self.stop)
        self.build()
        self.amount.trace_add("write",self.preview)
        self.speed.trace_add("write",self.preview)
        self.calculate()
        self.select("x")
        self.refresh()
        root.after(25,self.poll)

    def box(self,parent,bg=None,**kw):
        return tk.Frame(parent,bg=bg or parent["bg"],**kw)

    def label(self,parent,text,size=10,color=FG,bold=False,**kw):
        return tk.Label(parent,text=text,fg=color,bg=parent["bg"],
                        font=(FONT,size,"bold" if bold else "normal"),**kw)

    def button(self,p,text,cmd,bg=BORDER,fg=FG,**kw):
        return tk.Button(p,text=text,command=cmd,bg=bg,fg=fg,bd=0,highlightthickness=0,
                         font=(FONT,10,"bold"),activebackground="#88ebd4",activeforeground=BG,
                         disabledforeground="#7990a4",cursor="hand2",padx=10,pady=6,takefocus=False,**kw)

    def entry(self,p,var,width=9):
        return tk.Entry(p,textvariable=var,width=width,relief="flat",bg=WELL,fg=FG,
                        insertbackground=FG,highlightthickness=1,highlightbackground=BORDER,
                        highlightcolor=MINT,font=("Consolas",14))

    def build(self):
        r=self.root
        top=self.box(r)
        top.pack(fill="x",padx=20,pady=(14,10))
        self.label(top,"A 板  /  运动调试",16,FG,True).pack(side="left")
        self.connection=self.label(top,"未连接",10,FAINT)
        self.connection.pack(side="left",padx=12)
        self.stop_btn=self.button(top,"■  全部停止   Esc",self.stop,"#bc3442","white")
        self.stop_btn.configure(font=(FONT,12,"bold"),activebackground="#ed5361",activeforeground="white")
        self.stop_btn.pack(side="right")
        serial=self.box(r,PANEL)
        serial.pack(fill="x",padx=20,pady=(0,12))
        self.label(serial,"串口",10,FAINT).pack(side="left",padx=(12,8))
        self.ports=ttk.Combobox(serial,textvariable=self.port,state="readonly",width=34)
        self.ports.pack(side="left",ipady=4)
        self.refresh_btn=self.button(serial,"刷新",self.refresh)
        self.refresh_btn.pack(side="left",padx=8,pady=9)
        self.connect_btn=self.button(serial,"连接 A 板",self.toggle,MINT,BG)
        self.connect_btn.pack(side="left")
        self.query_btn=self.button(serial,"读取状态",self.query)
        self.query_btn.pack(side="left",padx=8)
        self.label(serial,"UART7   ·   115200   ·   8N1",9,FAINT).pack(side="left",padx=5)
        self.clearance=tk.Checkbutton(serial,text="行程已确认",variable=self.armed,command=self.preview,
                    bg=PANEL,fg=AMBER,activebackground=PANEL,activeforeground=FG,selectcolor=WELL,
                    cursor="hand2",takefocus=False)
        self.clearance.pack(side="right",padx=10)
        foot=self.box(r)
        foot.pack(side="bottom",fill="x",padx=20,pady=(6,10))
        self.message=self.label(foot,"请选择 USB 转 TTL 并连接。连接和读取状态均不会下发运动指令。",10,FAINT,anchor="w")
        self.message.pack(fill="x")
        self.label(foot,"软件停止依赖串口和控制板。断线时请用现场急停或切断动力；夹爪保持最后指令。",9,AMBER,anchor="w").pack(fill="x")
        logbox=self.box(r,PANEL)
        logbox.pack(side="bottom",fill="x",padx=20,pady=(10,0))
        row=self.box(logbox)
        row.pack(fill="x",padx=12,pady=(6,4))
        self.label(row,"通信日志",10,FG,True).pack(side="left")
        self.label(row,"单次目标   /   实时反馈   /   不重发运动指令",9,FAINT).pack(side="right")
        self.console=tk.Text(logbox,height=4,wrap="word",font=("Consolas",10),bg=WELL,fg="#c8d9e8",
                             bd=0,padx=9,pady=6,state="disabled")
        self.console.pack(fill="both",expand=True,padx=12,pady=(0,10))
        body=self.box(r)
        body.pack(fill="both",expand=True,padx=20)
        body.columnconfigure(0,weight=6,uniform="main")
        body.columnconfigure(1,weight=5,uniform="main")
        body.rowconfigure(0,weight=1)
        left=self.box(body,PANEL,padx=16,pady=12)
        left.grid(row=0,column=0,sticky="nsew",padx=(0,6))
        right=self.box(body)
        right.grid(row=0,column=1,sticky="nsew",padx=(6,0))
        for caption,items in (("机械臂",("x","z","yaw","absolute","grip")),("底盘",CHASSIS)):
            row=self.box(left)
            row.pack(fill="x",pady=(0,8))
            self.label(row,caption,10,FAINT,True,width=6,anchor="w").pack(side="left")
            for key in items:
                b=self.button(row,MODES[key][0],lambda k=key:self.select(k))
                b.configure(padx=5)
                b.pack(side="left",fill="x",expand=True,padx=2)
                self.mode_buttons[key]=b
        tk.Frame(left,bg=BORDER,height=1).pack(fill="x",pady=5)
        row=self.box(left)
        row.pack(fill="x",pady=(6,7))
        self.label(row,"方向",10,FAINT,width=6,anchor="w").pack(side="left")
        self.dirs=[]
        for sign in (1,-1):
            b=self.button(row,"",lambda s=sign:self.choose(s))
            b.pack(side="left",fill="x",expand=True,padx=2)
            self.dirs.append(b)
        row=self.box(left)
        row.pack(fill="x",pady=(0,6))
        self.amount_label=self.label(row,"",10,FAINT,anchor="w",width=11)
        self.amount_label.pack(side="left")
        self.amount_entry=self.entry(row,self.amount,9)
        self.amount_entry.pack(side="left",ipady=4)
        self.unit=self.label(row,"")
        self.unit.pack(side="left",padx=7)
        self.speed_frame=self.box(row)
        self.label(self.speed_frame,"底盘速度",10,FAINT).pack(side="left",padx=5)
        self.speed_entry=self.entry(self.speed_frame,self.speed,5)
        self.speed_entry.pack(side="left",ipady=4)
        self.label(self.speed_frame,"rpm",10,FAINT).pack(side="left",padx=5)
        self.presets=self.box(left)
        self.presets.pack(fill="x",pady=(0,6))
        self.hint=self.label(left,"",9,AMBER,anchor="w",justify="left",wraplength=455,height=2)
        self.hint.pack(fill="x")
        self.send_btn=self.button(left,"执行一次",self.execute,MINT,BG)
        self.send_btn.configure(font=(FONT,12,"bold"),pady=8)
        self.send_btn.pack(side="bottom",fill="x",pady=(8,0))
        self.summary=self.label(left,"",10,MINT,anchor="w",justify="left",height=2)
        self.summary.configure(bg=WELL,padx=10,pady=3)
        self.summary.pack(side="bottom",fill="x")
        self.progress=ttk.Progressbar(left,maximum=1,value=0)
        self.progress.pack(side="bottom",fill="x",pady=2)
        info=self.box(right,PANEL,padx=14,pady=10)
        info.pack(fill="x")
        row=self.box(info)
        row.pack(fill="x",pady=(0,5))
        self.label(row,"控制板反馈",12,FG,True).pack(side="left")
        self.stamp=self.label(row,"等待读取",9,FAINT)
        self.stamp.pack(side="right")
        self.readouts=[]
        for title in ("Yaw", "伸缩 X", "升降 Z", "夹爪 / 点动", "底盘", "底盘航向"):
            row=self.box(info)
            row.pack(fill="x",pady=1)
            self.label(row,title,10,FAINT,width=12,anchor="w").pack(side="left")
            item=self.label(row,"—",10,FG,True,anchor="w")
            item.pack(side="left")
            self.readouts.append(item)
        calc=self.box(right,PANEL,padx=14,pady=10)
        calc.pack(fill="both",expand=True,pady=(10,0))
        self.label(calc,"每圈位移标定",12,FG,True).pack(anchor="w")
        self.measured=self.label(calc,"完成一次 X 或 Z 运动后，输入尺量的位移。",10,FAINT,anchor="w")
        self.measured.pack(fill="x",pady=6)
        row=self.box(calc)
        row.pack(fill="x")
        self.label(row,"实测距离",10,FAINT).pack(side="left")
        self.entry(row,self.distance).pack(side="left",padx=8,ipady=3)
        self.label(row,"mm").pack(side="left")
        self.save_btn=self.button(row,"记录到 CSV",self.save)
        self.save_btn.pack(side="right")
        self.ratio=self.label(calc,"单次位移 ÷ 反馈圈数",11,MINT,True)
        self.ratio.pack(anchor="w",pady=(9,0))
        self.distance.trace_add("write",self.calculate)
        self.label(calc,"反馈为电机编码器估算，实际行程请用尺测量。",9,FAINT).pack(anchor="w",pady=(5,0))
        self.controls()


    def say(self,text,color=FAINT):
        self.message.configure(text=text[:115],fg=color)

    def log(self,text):
        # 窗口关闭后仍能追查实际下发的指令和故障，模拟测试不写现场日志。
        if self.opener is connect:
            try:
                DATA.parent.mkdir(exist_ok=True,parents=True)
                with (DATA.parent/"motion.log").open("a", encoding="utf8") as stream:
                    stream.write(f"{datetime.now().isoformat(timespec='milliseconds')}  {text}\n")
            except OSError:
                self.say("无法写入本地日志，请检查目录权限和空间。", AMBER)
        self.console.configure(state="normal")
        self.console.insert("end",datetime.now().strftime("%H:%M:%S")+"   "+text+"\n")
        if int(self.console.index("end-1c").split(".")[0])>400:
            self.console.delete("1.0","51.0")
        self.console.see("end")
        self.console.configure(state="disabled")

    def select(self,kind):
        if self.busy:return
        self.mode=kind
        title,positive,negative,caption,unit,initial,presets,hint=MODES[kind]
        self.armed.set(False)
        for key,button in self.mode_buttons.items():
            button.configure(bg=MINT if key==kind else BORDER,fg=BG if key==kind else FG)
        self.dirs[0].configure(text=positive)
        self.dirs[1].configure(text=negative)
        self.amount_label.configure(text=caption)
        self.unit.configure(text=unit)
        self.hint.configure(text=hint)
        self.amount_entry.configure(state="normal")
        self.amount.set(initial)
        if kind=="grip":self.amount_entry.configure(state="disabled")
        if kind in CHASSIS:self.speed_frame.pack(side="right")
        else:self.speed_frame.pack_forget()
        for button in self.presets.winfo_children():button.destroy()
        for value in presets:
            self.button(self.presets,value+unit,lambda v=value:self.amount.set(v)).pack(side="left",padx=(0,5))
        self.progress.configure(value=0)
        self.choose(-1 if kind=="z" else 1)

    def choose(self,sign):
        if self.busy:return
        self.armed.set(False)
        self.sign=sign
        for n,b in enumerate(self.dirs):
            chosen=sign==(1 if n==0 else -1)
            b.configure(bg="#296564" if chosen else WELL,fg=MINT if chosen else FAINT)
        self.preview()

    def plan(self):
        return make_plan(self.mode,self.sign,self.amount.get(),self.speed.get())

    def preview(self,*trace_args):
        if trace_args:
            self.armed.set(False)
        if self.busy:
            self.send_btn.configure(state="disabled")
            return
        ok=False
        try:
            plan=self.plan()
            name=MODES[self.mode][0]
            action=MODES[self.mode][1 if self.sign>0 else 2]
            if self.mode in LIMIT:
                desc=(f"一次发送 {round(abs(plan.value)*PULSES)} 脉冲   ·   {AXIS_RPM[self.mode]} rpm"
                      f"   ·   匀速约 {plan.travel_time:.2f} 秒")
            elif self.mode in CHASSIS:
                desc=f"速度上限 {plan.speed} rpm"
            elif self.mode=="grip":
                desc="请确认夹爪区域无人"
            else:
                desc="单次角度目标   ·   持续读取角度反馈"
            detail=("" if self.mode=="grip" else fmt(abs(plan.value))+MODES[self.mode][4])
            supported = not plan.continuous or self.continuous is True
            if not supported:
                desc = {"x": "X 单次最多 0.1 圈", "z": "Z 单次最多 0.25 圈",
                        "yaw": "相对 Yaw 单次最多 3°"}[self.mode] + "，超限不发送、不拆段"
            detail_line = f"动作指令   {plan.command}" if supported else "长行程需要配套固件"
            self.summary.configure(text=f"{desc}\n{detail_line}",fg=MINT if supported else AMBER)
            self.send_btn.configure(text=f"执行   {name}   {action}   {detail}")
            ok=supported
        except ValueError as exc:
            self.summary.configure(text=str(exc),fg=AMBER)
            self.send_btn.configure(text="检查输入")
        ready=ok and self.linked and self.armed.get() and not self.stopping and not self.quitting
        self.send_btn.configure(state="normal" if ready else "disabled",bg=MINT if ready else BORDER)

    def controls(self):
        idle=self.worker is None
        free=not self.busy and not self.stopping
        self.ports.configure(state="readonly" if idle else "disabled")
        self.refresh_btn.configure(state="normal" if idle else "disabled")
        self.connect_btn.configure(text="连接 A 板" if idle else "断开连接",
                                   state="normal" if free else "disabled")
        self.query_btn.configure(state="normal" if free and self.linked else "disabled")
        self.clearance.configure(state="normal" if free and self.linked else "disabled")
        for b in (*self.mode_buttons.values(),*self.dirs,*self.presets.winfo_children(),self.speed_entry):
            b.configure(state="normal" if free else "disabled")
        self.amount_entry.configure(state="normal" if free and self.mode!="grip" else "disabled")
        self.preview()

    def refresh(self):
        if self.worker:return
        ports=sorted(comports(),key=lambda p:p.device)
        values=[f"{p.device}   {p.description}" for p in ports]
        self.ports.configure(values=values)
        match=[i for i,p in enumerate(ports) if (p.vid,p.pid)==(6790,21971)]
        if len(match)==1:self.ports.current(match[0])
        elif self.port.get() not in values:self.port.set("")

    def toggle(self):
        if self.busy:return
        if self.worker:
            self.worker.closing.set()
            self.say("正在断开串口。")
            self.linked=False
            self.armed.set(False)
            self.controls()
            return
        if not self.port.get():
            self.say("请连接 USB 转 TTL，然后刷新串口。",AMBER)
            return
        port=self.port.get().split()[0]
        self.worker=Worker(port,self.events,self.opener)
        self.armed.set(False)
        self.busy=True
        self.connection.configure(text="正在核对协议",fg=AMBER)
        self.log(f"{port}   115200 8N1   读取 arm status / status")
        self.controls()
        self.worker.start()

    def query(self):
        if self.worker and self.linked and not self.busy:
            self.armed.set(False)
            self.busy=True
            self.worker.commands.put_nowait("query")
            self.controls()

    def execute(self):
        if not (self.linked and self.worker and self.armed.get()) or self.busy or self.stopping:return
        try:plan=self.plan()
        except ValueError as e:
            self.say(str(e),RED)
            return
        if plan.continuous and self.continuous is not True:return
        self.armed.set(False)
        self.active=plan
        self.busy=True
        self.progress.configure(maximum=1,value=0)
        self.summary.configure(text="正在检查机械臂与底盘状态…",fg=AMBER)
        self.say("运动中请留意实际行程。按 Esc 可请求停止。",AMBER)
        self.log(f"{MODES[plan.kind][0]}  {plan.value:+g} {MODES[plan.kind][4]}   单次目标")
        if plan.kind in LIMIT:
            self.record=None
            self.distance.set("")
            self.measured.configure(text="等待读回编码器变化…")
        self.controls()
        self.worker.commands.put_nowait(plan)

    def stop(self,event=None):
        self.armed.set(False)
        if not self.worker or not self.linked:
            self.say("串口未连接，停止指令无法发送。请现场切断动力。",RED)
        elif not self.stopping:
            self.stopping=True
            self.busy=True
            self.worker.stop_signal.set()
            self.say("正在发送停止请求，检查实物是否已经停止。",RED)
            self.log("操作员停止，终止当前动作")
        self.controls()
        return "break"

    def arm_status(self,a):
        self.readouts[0].configure(text=f"{a.actual:.2f}°    目标 {a.target:.2f}°    "
                                     +("到位" if a.settled else "控制中" if a.active else "空闲")
                                     if a.zero else "反馈未就绪",fg=FG if a.zero else RED)
        for j,axis in enumerate(("x","z"),1):
            count=getattr(a,axis)
            ok=getattr(a,axis+"_ok")
            self.readouts[j].configure(text=f"{count:+d} 计数    {count/COUNTS:+.4f} 圈" if ok else "反馈已失效",
                                       fg=FG if ok else RED)
        self.readouts[3].configure(text=("张开指令" if a.grip=="open" else "闭合指令")+"    "+a.jog)

    def base_status(self,b):
        state=["空闲","运动中","稳定中","已到位","反馈丢失"][b.state]
        xy=f"    X {b.x:.2f}   Y {b.y:.2f} cm" if b.speed else "    原地转向"
        self.readouts[4].configure(text=state+xy,fg=RED if b.state==4 else FG)
        self.readouts[5].configure(text=f"{b.yaw:.2f}°    "+(f"上限 {b.speed:g} rpm" if b.speed else "IMU"))

    def calculate(self,*_):
        self.save_btn.configure(state="disabled")
        if self.record:
            try:
                mm=float(number(self.distance.get(),.001,5000))
                self.ratio.configure(text=f"{mm/abs(self.record[3]):.4f} mm / 圈")
                self.save_btn.configure(state="normal")
            except ValueError:self.ratio.configure(text="填入大于零的实测距离")
        else:self.ratio.configure(text="单次位移 ÷ 反馈圈数")

    def save(self):
        if not self.record:return
        try:
            ratio=save_record(self.record,self.distance.get())
        except (OSError,ValueError) as error:
            self.say(f"记录失败  {error}",RED)
            return
        self.log(f"{self.record[1].upper()}   {self.distance.get()} mm   每圈 {ratio:.4f} mm")
        self.say("已保存到 tools / measurements / arm_travel.csv",MINT)
        self.record=None
        self.save_btn.configure(state="disabled")

    def receive(self,kind,value):
        if kind=="log":
            self.log(value)
            return
        if kind in ("arm","base"):
            (self.arm_status if kind=="arm" else self.base_status)(value)
            self.stamp.configure(text="采样 "+datetime.now().strftime("%H:%M:%S"),fg=FAINT)
            return
        if kind=="version":
            self.continuous=value
            self.log("固件支持连续运动" if value else "旧固件，仅支持原有短行程。请先更新 A 板。")
            return
        if kind=="progress":
            ratio,detail=value
            self.progress.configure(value=max(0,min(1,ratio)))
            if monotonic()-getattr(self,"last_progress_log",0)>.75:
                self.log(detail)
                self.last_progress_log=monotonic()
            if self.active:
                self.summary.configure(text=f"{detail}\n{self.active.command}",fg=MINT)
            return
        if kind=="distance":
            self.measured.configure(text=f"本次反馈    {value:+.5f} 圈")
            return
        if kind=="closed":
            self.active=None
            self.worker=None
            self.continuous=None
            self.linked=self.stopping=self.busy=False
            self.armed.set(False)
            self.connection.configure(text="未连接",fg=FAINT)
            self.stamp.configure(text="离线")
            for label in self.readouts:label.configure(text="—")
        elif kind=="offline":
            if self.active and self.active.kind in LIMIT:
                self.measured.configure(text="串口异常，本次不参与标定")
            self.linked=False
            self.armed.set(False)
            self.say("串口不可用  "+value,RED)
            self.log(value)
        elif kind=="sync":
            self.linked=True
            self.busy=self.stopping
            self.connection.configure(text=self.worker.port + ("  连续版" if self.continuous else "  旧固件"),
                                      fg=MINT if self.continuous else AMBER)
            self.say("状态已更新。先选轴、方向和数值，再勾选「行程已确认」执行。",MINT)
            a,b=value
            self.log(f"状态  X={a.x}  Z={a.z}  Yaw={a.actual:.2f}°  jog={a.jog}  底盘 state={b.state}")
        elif kind in ("failed","stopped"):
            self.armed.set(False)
            if kind=="stopped":self.stopping=False
            self.busy=self.stopping
            if self.active and self.active.kind in LIMIT:
                self.measured.configure(text="已中断  " + self.measured.cget("text")[:30])
            self.active=None
            self.say(value,RED if kind=="failed" else AMBER)
            self.log(value)
            self.stamp.configure(text="请重新读取",fg=AMBER)
        elif kind=="done":
            plan,result=value
            self.active=None
            self.busy=self.stopping
            self.progress.configure(value=1)
            if plan.kind in LIMIT:
                self.record=(datetime.now().isoformat(timespec="seconds"),plan.kind,plan.value,result)
                self.measured.configure(text=f"{plan.kind.upper()}    指令 {plan.value:+.5f} 圈    反馈 {result:+.5f} 圈")
                self.calculate()
                result="运动到位，填写本次尺量距离可计算每圈位移。"
            self.log(result)
            self.say(result,MINT)
        self.controls()

    def poll(self):
        try:
            while True:self.receive(*self.events.get_nowait())
        except Empty:pass
        if self.quitting and not self.worker:
            self.root.destroy()
            return
        self.root.after(25,self.poll)

    def close(self):
        if self.quitting:return
        self.quitting=True
        if self.worker:
            if self.linked and (self.active or self.busy):self.stop()
            self.worker.closing.set()
        self.controls()


if __name__=="__main__":
    root=tk.Tk()
    Panel(root)
    root.mainloop()

