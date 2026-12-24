"""桌面离线与相机调试入口。只处理图像，不连接控制板。"""
import json
from pathlib import Path
from queue import Queue, Empty
import sys
from threading import Event, Thread
from time import monotonic, strftime
import tkinter as tk
from tkinter import ttk, filedialog
import cv2
from PIL import Image, ImageTk
from competition_task import parse_task, ZH
from competition_flow import target
from competition_vision import Vision, CONFIG, geometry, load_settings

MODES = {"扫描二维码":"qr", "物料顶面":"material", "放置数字圈":"ring", "同色码垛":"stack"}
NAMES = {v:k for k,v in ZH.items()}
NAMES.update({str(k):k for k in (1,2,3)})


def run_source(source,settings,options,output,stop):
    cap = None
    try:
        vision = Vision(settings)
        still = isinstance(source,str) and Path(source).suffix.lower() in (".jpg",".png",".bmp",".jpeg")
        live = isinstance(source,int)
        if still:
            from numpy import fromfile, uint8
            raw = cv2.imdecode(fromfile(source,uint8),1)
            if raw is None:
                raise ValueError("图像读取失败")
        else:
            cap = cv2.VideoCapture(source,cv2.CAP_DSHOW if live and sys.platform=="win32" else cv2.CAP_ANY)
            if not cap.isOpened():
                raise ValueError("无法打开相机或视频，请检查编号和占用")
            if live:
                cap.set(3,640)
                cap.set(4,480)
                cap.set(cv2.CAP_PROP_BUFFERSIZE,1)
            fps = cap.get(cv2.CAP_PROP_FPS) or 30
        index = 0
        while not stop.is_set():
            if not still:
                ok,raw = cap.read()
                if not ok:
                    raise ValueError("相机断开" if live else "视频已结束")
            mode,goal,version = options()
            start = monotonic()
            res = vision.process(raw,mode,goal,start if live or still else index/fps,version)
            elapsed = (monotonic()-start)*1000
            if output.empty() and (mode,goal,version)==options():
                output.put((version,raw,res,elapsed))
            if not live:
                stop.wait(.1 if still else max(0,1/fps-elapsed/1000))
            index += 1
    except Exception as exc:
        output.put(str(exc))
    finally:
        if cap is not None:
            cap.release()


class Window:
    def __init__(self,root):
        self.root = root
        root.title("智能搬运  |  视觉与任务演练")
        root.geometry("1190x760")
        self.cfg = load_settings()
        self.jobs = []
        self.key = ("qr",None,0)
        self.last_code = ""
        self.output = Queue()
        self.thread = self.source = self.pending = self.frame = self.drag = None
        bar = ttk.Frame(root,padding=8)
        bar.pack(fill="x")
        self.index = tk.StringVar(value="2")
        ttk.Label(bar,text="相机编号 ").pack(side="left")
        ttk.Spinbox(bar,from_=0,to=12,textvariable=self.index,width=4).pack(side="left")
        for title,cmd in [("打开相机",self.camera),("打开视频 / 图片",self.file),
                          ("保存样本",self.save),("重载参数",self.reload),("重新扫码",self.scan)]:
            ttk.Button(bar,text=title,command=cmd).pack(side="left",padx=4)
        self.mode = ttk.Combobox(bar,values=list(MODES),state="readonly",width=12)
        self.mode.current(0)
        self.goal = ttk.Combobox(bar,values=list(NAMES),state="readonly",width=7)
        for widget in (self.mode,self.goal):
            widget.pack(side="left",padx=3)
            widget.bind("<<ComboboxSelected>>",self.choose)
        self.status = tk.StringVar(value="请选择相机、视频或图片。此界面不发送电机指令。")
        ttk.Label(root,textvariable=self.status,padding=9).pack(side="bottom",fill="x")
        panel = ttk.Frame(root,padding=10,width=340)
        panel.pack(side="right",fill="y")
        panel.pack_propagate(False)
        self.canvas = tk.Canvas(root,bg="#101c2b",highlightthickness=0)
        self.canvas.pack(side="left",expand=True,fill="both")
        self.canvas.bind("<ButtonPress-1>",self.begin)
        self.canvas.bind("<ButtonRelease-1>",self.end)
        self.code = tk.StringVar()
        ttk.Label(panel,text="任务码与搬运顺序",font=("Microsoft YaHei UI",13,"bold")).pack(anchor="w")
        row = ttk.Frame(panel)
        row.pack(fill="x",pady=5)
        ttk.Entry(row,textvariable=self.code,width=20).pack(side="left",expand=True,fill="x")
        ttk.Button(row,text="解析",command=self.plan).pack(side="right")
        self.listing = tk.Listbox(panel,height=11,font=("Microsoft YaHei UI",10),exportselection=False)
        self.listing.pack(fill="x")
        self.listing.bind("<<ListboxSelect>>",self.select)
        ttk.Button(panel,text="下一步演练  →",command=self.advance).pack(fill="x",pady=6)
        self.summary = tk.StringVar(value="读码后选择任务行，切换对应目标。")
        ttk.Label(panel,textvariable=self.summary,wraplength=310,foreground="#08685b",
                  font=("Microsoft YaHei UI",11,"bold")).pack(anchor="w",pady=6)
        self.details = tk.StringVar()
        ttk.Label(panel,textvariable=self.details,wraplength=312).pack(anchor="w",pady=5)
        ttk.Label(panel,text="拖框设物料 ROI · 双击恢复全图\n白十字伺服点 · 紫菱形预测点\n正向全图  +u 向右  +v 向下\n静态图片仅作识别演示",foreground="#486175").pack(side="bottom",anchor="w")
        self.canvas.bind("<Double-Button-1>",lambda e:self.set_roi([0,0,1,1]))
        root.protocol("WM_DELETE_WINDOW",self.close)
        root.after(30,self.poll)

    def camera(self):
        if self.index.get().isdigit():
            self.start(int(self.index.get()))

    def file(self):
        name = filedialog.askopenfilename(filetypes=[("视频或图片","*.mp4 *.avi *.mov *.mkv *.png *.jpg *.jpeg *.bmp")])
        if name:
            self.start(name)

    def start(self,source):
        if self.thread:
            self.stop.set()
        self.pending = source
        self.status.set("正在切换画面…")
        self.frame = None

    def close(self):
        if self.thread:
            self.stop.set()
        self.root.destroy()

    def scan(self):
        self.last_code = ""
        self.mode.current(0)
        self.jobs = []
        self.listing.delete(0,"end")
        self.code.set("")
        self.choose()

    def choose(self,event=None):
        mode = MODES[self.mode.get()]
        choices = [] if mode=="qr" else list("123") if mode=="ring" else list(ZH.values())
        self.goal.configure(values=choices)
        if self.goal.get() not in choices:
            self.goal.set(choices[0] if choices else "")
        self.key = (mode,NAMES.get(self.goal.get()),self.key[2]+1)
        self.details.set("")
        self.summary.set("等待识别")
        self.frame = None

    def plan(self):
        try:
            jobs = parse_task(self.code.get())
        except ValueError as exc:
            self.summary.set(str(exc))
            self.jobs = []
            self.listing.delete(0,"end")
            return
        self.last_code = self.code.get()
        self.jobs = jobs
        self.listing.delete(0,"end")
        for j in jobs:
            self.listing.insert("end",j.label)
        self.summary.set(f"{len(jobs)} 步 · 点击任务行切换识别" + (" · 短码仅第一批" if len(jobs)==12 else ""))

    def select(self,event=None):
        if not self.listing.curselection():
            return
        j = self.jobs[self.listing.curselection()[0]]
        mode,goal = target(j)
        self.mode.set(next(k for k,v in MODES.items() if v==mode))
        self.goal.set(ZH.get(goal,str(goal)))
        self.choose()

    def advance(self):
        i = (self.listing.curselection() or [-1])[0]+1
        if i<len(self.jobs):
            self.listing.selection_clear(0,"end")
            self.listing.selection_set(i)
            self.listing.see(i)
            self.select()

    def poll(self):
        if self.pending is not None and (not self.thread or not self.thread.is_alive()):
            self.source,self.pending = self.pending,None
            self.output = Queue()
            self.stop = Event()
            self.thread = Thread(target=run_source,daemon=True,
                                 args=(self.source,self.cfg,lambda:self.key,self.output,self.stop))
            self.thread.start()
        if self.pending is None:
            try:
                result = self.output.get_nowait()
            except Empty:
                pass
            else:
                if isinstance(result,str):
                    self.status.set(result)
                    self.summary.set("画面已停止")
                elif result[0]==self.key[2]:
                    self.render(*result[1:])
        self.root.after(20,self.poll)

    def render(self,raw,res,elapsed):
        im = res.image.copy()
        self.frame = raw,res
        h,w = im.shape[:2]
        (l,t,r,b),aim = geometry(im.shape,self.cfg)
        if self.key[0]=="qr":
            if res.code and self.last_code!=res.code:
                self.last_code = res.code
                self.code.set(res.code)
                self.plan()
            elif not res.code:
                self.summary.set(res.message or "等待任务码")
        else:
            cv2.rectangle(im,(l,t),(r-1,b-1),(218,203,70),1)
            cv2.drawMarker(im,tuple(map(round,aim)),(255,255,255),0,22,2)
            a = res.alignment
            self.summary.set(("静态图演示" if isinstance(self.source,str) and Path(self.source).suffix.lower() in (".jpg",".png",".bmp",".jpeg") else "对准稳定" if a.ready else "正在对准")+
                             f"   Δu {a.error[0]:+.1f}   Δv {a.error[1]:+.1f} px" if a else "目标缺失、重复或置信度不足")
        lines = []
        for o in res.items:
            ring = hasattr(o,"digit")
            xy = tuple(map(round,o.center))
            color = (50,240,200) if ring else o.draw_bgr
            label = str(o.digit or "?") if ring else o.color
            cv2.ellipse(im,(o.center if ring else o.raw_center,o.axes,o.angle),color,2,cv2.LINE_AA)
            cv2.drawMarker(im,xy,color,0,14,2)
            pt = (max(2,xy[0]-20),max(18,xy[1]-round(max(o.axes)/2)-6))
            for col,thick in [((5,10,16),4),(color,1)]:
                cv2.putText(im,label,pt,0,.6,col,thick,cv2.LINE_AA)
            lines.append(f"{label if ring else o.name}   ({o.center[0]:.1f}, {o.center[1]:.1f})   {o.score:.2f}")
            if not ring and o.predicted:
                cv2.drawMarker(im,tuple(map(round,o.predicted)),(255,64,255),cv2.MARKER_DIAMOND,14,2)
                lines.append("   预测 (%.1f, %.1f)" % o.predicted)
        self.details.set("\n".join(lines[:10]))
        cw,ch = self.canvas.winfo_width(),self.canvas.winfo_height()
        s = min(cw/w,ch/h)
        self.scale = s,(cw-s*w)/2,(ch-s*h)/2
        im = cv2.resize(im,(max(1,int(s*w)),max(1,int(s*h))))
        self.photo = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(im,cv2.COLOR_BGR2RGB)))
        self.canvas.delete("all")
        self.canvas.create_image(cw/2,ch/2,image=self.photo)
        self.status.set(f"{w} × {h}   |   {elapsed:.1f} ms   |   伺服点 {aim}   |   预测 {self.cfg['lead_ms']} ms   |   仅视觉演练")

    def begin(self,e):
        self.drag = e.x,e.y

    def end(self,e):
        if not self.drag or not self.frame:
            return
        s,x,y = self.scale
        h,w = self.frame[0].shape[:2]
        l,r = sorted((self.drag[0],e.x))
        t,b = sorted((self.drag[1],e.y))
        if min(r-l,b-t)>45:
            self.set_roi([max(0,(l-x)/s/w),max(0,(t-y)/s/h),min(1,(r-x)/s/w),min(1,(b-y)/s/h)])
        self.drag = None

    def set_roi(self,rect):
        try:
            cfg = load_settings()
            cfg["roi"] = [round(k,5) for k in rect]
            geometry(self.frame[0].shape if self.frame else (480,640),cfg)
            tmp = CONFIG.with_suffix(".tmp")
            tmp.write_text(json.dumps(cfg,indent=2)+"\n","utf8")
            tmp.replace(CONFIG)
            self.reload()
        except (ValueError,OSError) as exc:
            self.summary.set(str(exc))

    def reload(self):
        try:
            self.cfg = load_settings()
            if self.source is not None:
                self.start(self.source)
        except (ValueError,OSError,KeyError) as exc:
            self.summary.set(str(exc))

    def save(self):
        if self.frame:
            raw,res = self.frame
            folder = CONFIG.parent/"competition_samples"
            folder.mkdir(exist_ok=True)
            path = folder/(strftime("%Y%m%d_%H%M%S_")+str(int(monotonic()*1000)))
            cv2.imencode(".png",raw)[1].tofile(str(path.with_suffix(".png")))
            from dataclasses import asdict
            info = dict(mode=self.key[:2],config=self.cfg,items=[asdict(o) for o in res.items],
                        alignment=asdict(res.alignment) if res.alignment else None,code=res.code)
            path.with_suffix(".json").write_text(json.dumps(info,ensure_ascii=False,indent=2),"utf8")
            self.summary.set("已保存相机原帧与正向坐标 "+path.name)


if __name__=="__main__":
    root = tk.Tk()
    Window(root)
    root.mainloop()
