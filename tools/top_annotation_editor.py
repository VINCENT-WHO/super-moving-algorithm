"""六色物料顶面复核工具。鼠标操作以原图像素为准。"""
import argparse
from copy import deepcopy
import math
import tkinter as tk
from tkinter import ttk, messagebox
from PIL import Image, ImageTk

from top_annotation_store import CN, GEOM, DEFAULT, Store, ellipse, polygon, set_color, valid

BG, CARD, EDGE = "#101923", "#1b2a38", "#354959"
FG, MUTED, GREEN, GOLD, RED = "#edf6fa", "#a7bbc9", "#64ead1", "#ffce70", "#ff8680"
COLORS = ["#fed15b", "#84ddf3", "#acbac7", "#6fda86", "#ff8279", "#739cff"]
STATES = ["全部状态", "待复核", "已复核", "已修改", "已废弃", "原优先帧"]
FONT = "Microsoft YaHei UI"


def fmt(i, rec):
    star = any(o["check_first"] for o in rec["frame"]["objects"])
    return i + ("  *" if star else "")


def convert(o, kind, dx, dy):
    """计算一次相对拖动，角度为顺时针。"""
    x, y, a, b, t = (o[k] for k in GEOM)
    u = math.radians(t)
    cs, sn = math.cos(u), math.sin(u)
    if kind == "move":
        x, y = x+dx, y+dy
    elif kind == "turn":
        t = math.degrees(math.atan2(dy, dx)) + 90
    elif kind == "a":
        a = max(2, abs(dx*cs+dy*sn))
    elif kind == "b":
        b = max(2, abs(dy*cs-dx*sn))
    else:
        a, b = a*dx, b*dx
    e = ellipse(x, y, a, b, t, o["class_id"])
    e["check_first"] = o["check_first"]
    return e


class Editor:
    def __init__(self, root, store):
        self.root, self.s = root, store
        root.title("物料顶面 · 标注修正")
        root.configure(bg=BG)
        root.geometry(f"{min(1390,root.winfo_screenwidth()-50)}x{min(880,root.winfo_screenheight()-95)}")
        root.minsize(1090, 690)
        root.option_add("*Font", (FONT, 10))
        root.option_add("*TCombobox*Listbox.font", (FONT, 10))
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.cur = None
        self.sel = -1
        self.drag = self.preview = None
        self.origin = (0,0)
        self.scale = 1
        self.zoom = 1
        self.marks = True
        self.adding = False
        self.raster = None
        self.typed = False
        self.handles = []
        self.items = []
        self.photo = None
        self.ui()
        self.keys()
        self.filter(pref=store.last)

    def bar(self, parent, **kw):
        return tk.Frame(parent, bg=kw.pop("bg", parent["bg"]), **kw)

    def label(self, p, text, size=10, color=FG, bold=False, **kw):
        return tk.Label(p, text=text, bg=p["bg"], fg=color,
                        font=(FONT,size,"bold" if bold else "normal"), **kw)

    def button(self,p,text,cmd,accent=False,fg=FG):
        return tk.Button(p, text=text, command=cmd, bg=GREEN if accent else EDGE,
                         fg=BG if accent else fg, activebackground="#a6f6e6", activeforeground=BG,
                         bd=0, relief="flat", padx=10, pady=6, cursor="hand2", takefocus=False)

    def combo(self,p,values,w):
        cb=ttk.Combobox(p,values=values,width=w,state="readonly",font=(FONT,10))
        cb.current(0)
        cb.pack(side="left", padx=(0,7),ipady=4)
        return cb

    def ui(self):
        r=self.root
        top=self.bar(r)
        top.pack(fill="x",padx=16,pady=(12,8))
        self.label(top,"物料顶面  /  标注修正",15,FG,True).pack(side="left")
        self.count=self.label(top,"",10,GREEN)
        self.count.pack(side="left",padx=14)
        self.button(top,"确认并下一张  ↵",self.confirm,True).pack(side="right")
        self.savebtn=self.button(top,"保存修改  Ctrl+S",self.save)
        self.savebtn.pack(side="right",padx=8)
        self.button(top,"撤销  Ctrl+Z",self.undo).pack(side="right")

        nav=self.bar(r)
        nav.pack(fill="x",padx=16,pady=(0,9))
        self.status=self.combo(nav,STATES,10)
        self.split=self.combo(nav,["全部划分","训练集","验证集"],9)
        self.video=self.combo(nav,["全部视频"]+sorted({i[:3] for i in self.s.ids}),9)
        self.color=self.combo(nav,["全部颜色"]+CN+["空场景"],9)
        for b in (self.status,self.split,self.video,self.color):
            b.bind("<<ComboboxSelected>>",lambda e:self.filter(pref=self.cur))
        self.priority=tk.BooleanVar()
        tk.Checkbutton(nav,text="优先复核",variable=self.priority,command=lambda:self.filter(pref=self.cur),
                       fg=GOLD,bg=BG,activebackground=BG,activeforeground=FG,selectcolor=CARD,
                       cursor="hand2").pack(side="left",padx=(0,9))
        self.button(nav,"←",lambda:self.step(-1)).pack(side="left",padx=(0,5))
        self.jump=ttk.Combobox(nav,width=16,font=("Consolas",11))
        self.jump.pack(side="left",ipady=4)
        self.jump.bind("<<ComboboxSelected>>",self.jump_to)
        self.jump.bind("<Return>",self.jump_to)
        self.button(nav,"→",lambda:self.step(1)).pack(side="left",padx=5)
        self.pos=self.label(nav,"",10,MUTED)
        self.pos.pack(side="left")
        self.button(nav,"清除筛选",self.reset).pack(side="right")

        foot=self.bar(r,bg=CARD)
        foot.pack(side="bottom",fill="x")
        self.notice=self.label(foot,"",10,MUTED,anchor="w")
        self.notice.pack(fill="x",padx=15,pady=7)
        body=self.bar(r)
        body.pack(fill="both",expand=True,padx=16,pady=(0,12))
        side=self.bar(body,bg=CARD,width=298)
        side.pack(side="right",fill="y",padx=(12,0))
        side.pack_propagate(False)
        view=self.bar(body)
        view.pack(fill="both",expand=True)
        tools=self.bar(view,bg=CARD)
        tools.pack(side="bottom",fill="x")
        self.info=self.label(tools,"",9,MUTED)
        self.info.pack(side="left",padx=7)
        for txt,cmd in [("适配",lambda:self.magnify(1)),("+",lambda:self.magnify(self.zoom*1.4)),
                        ("−",lambda:self.magnify(self.zoom/1.4)),("显示 / 隐藏  空格",self.toggle)]:
            self.button(tools,txt,cmd).pack(side="right",padx=2,pady=3)
        self.canvas=tk.Canvas(view,bg="#080e15",highlightthickness=0,cursor="crosshair")
        self.canvas.pack(fill="both",expand=True)
        c=self.canvas
        c.bind("<Configure>",lambda e:self.draw())
        c.bind("<ButtonPress-1>",self.press)
        c.bind("<B1-Motion>",self.motion)
        c.bind("<ButtonRelease-1>",self.release)
        c.bind("<Button-3>",self.menu)
        c.bind("<MouseWheel>",self.wheel)
        c.bind("<Button-2>",self.pan_start)
        c.bind("<B2-Motion>",self.pan)
        self.card=self.label(side,"",11,GREEN,True,anchor="w")
        self.card.pack(fill="x",padx=12,pady=(10,4))
        self.list=tk.Listbox(side,height=4,bg=BG,fg=FG,bd=0,highlightthickness=0,selectbackground=EDGE,
                             selectforeground=GREEN,exportselection=False,font=(FONT,10),activestyle="none")
        self.list.pack(fill="x",padx=12)
        self.list.bind("<<ListboxSelect>>",self.choose)
        row=self.bar(side)
        row.pack(fill="x",padx=12,pady=8)
        self.addbtn=self.button(row,"＋ 添加  A",self.add,fg=GREEN)
        self.addbtn.pack(side="left",fill="x",expand=True)
        self.button(row,"删除目标  Del",self.delete,fg=RED).pack(side="right",padx=(6,0))
        self.label(side,"物料颜色   ·   也可右键目标",9,MUTED).pack(anchor="w",padx=12)
        grid=self.bar(side)
        grid.pack(fill="x",padx=12,pady=5)
        self.swatches=[]
        self.paint=0
        for j,name in enumerate(CN):
            grid.columnconfigure(j%3,weight=1,uniform="h")
            b=self.button(grid,"● "+name,lambda k=j:self.recolor(k),fg=COLORS[j])
            b.configure(padx=2,pady=3)
            b.grid(row=j//3,column=j%3,sticky="ew",padx=1,pady=1)
            self.swatches.append(b)
        self.label(side,"椭圆参数   ·   原图像素",9,MUTED).pack(anchor="w",padx=12,pady=(4,0))
        box=self.bar(side)
        box.pack(fill="x",padx=12,pady=(2,7))
        self.fields=[]
        for j,name in enumerate(["中心 X","中心 Y","长半轴","短半轴","角度 °"]):
            row,col=divmod(j,2)
            self.label(box,name,9).grid(row=row,column=2*col,sticky="w",pady=3)
            field=tk.Entry(box,width=8,bg=BG,fg=FG,insertbackground=FG,bd=0,font=("Consolas",11))
            field.grid(row=row,column=2*col+1,padx=(4,8),ipady=3)
            field.bind("<Return>",self.apply_fields)
            field.bind("<KeyRelease>",self.track_fields)
            self.fields.append(field)
        self.button(box,"应用参数",self.apply_fields).grid(row=2,column=2,columnspan=2,sticky="ew")
        self.rejectbtn=self.button(side,"废弃整张图片  D",self.discard,fg=RED)
        self.rejectbtn.pack(fill="x",padx=12,pady=(3,7))
        self.label(side,"拖动十字移动，拖动方块调整半轴\n黄色手柄旋转，滚轮等比缩放椭圆\nCtrl + 滚轮放大原图，中键平移\n← → 换帧，Esc 取消当前操作",
                   9,MUTED,justify="left").pack(anchor="w",padx=12)

    def keys(self):
        actions={"Left":lambda:self.step(-1),"Right":lambda:self.step(1),"Return":self.confirm,
                 "Delete":self.delete,"a":self.add,"d":self.discard,"space":self.toggle,"Escape":self.cancel}
        def handle(e):
            key=e.keysym.lower()
            if e.state&4 and key in ("s","z"):
                (self.save if key=="s" else self.undo)()
                return "break"
            if e.widget in self.fields or e.widget==self.jump:
                if e.keysym=="Escape": self.cancel()
                return
            fn=actions.get(e.keysym) or actions.get(key)
            if fn:
                fn()
                return "break"
        self.root.bind("<KeyPress>",handle)

    @property
    def rec(self):
        return self.s.records[self.cur]

    @property
    def objects(self):
        return self.rec["frame"]["objects"] if self.cur else []

    def say(self,text,color=MUTED):
        self.notice.configure(text=text,fg=color)

    def matches(self,i):
        rec=self.s.records[i]
        objs=rec["frame"]["objects"]
        mode=self.status.current()
        if rec["rejected"] != (mode==4): return False
        if mode==1 and rec["reviewed"] or mode==2 and not rec["reviewed"]:return False
        if mode==3 and not rec["modified"] or mode==5 and not rec["initial_priority"]:return False
        if self.priority.get() and not any(o["check_first"] for o in objs):return False
        if self.split.current() and self.split.current()!=(1 if rec["frame"]["split"]=="train" else 2):return False
        if self.video.current() and not i.startswith(self.video.get()+"_"):return False
        c=self.color.current()
        return c==0 or (c==7 and not objs) or any(o["class_id"]==c-1 for o in objs)

    def reset(self):
        for b in (self.status,self.split,self.video,self.color):b.current(0)
        self.priority.set(False)
        self.filter(pref=self.cur)

    def filter(self,pref=None):
        if not self.finish_fields():return
        self.items=[i for i in self.s.ids if self.matches(i)]
        self.jump["values"]=[fmt(i,self.s.records[i]) for i in self.items]
        i=pref if pref in self.items else next((k for k in self.items if pref and k>pref),None)
        self.show(i or (self.items[0] if self.items else None))

    def jump_to(self,event=None):
        value=self.jump.get().replace("*","").strip().lower()
        if value in self.s.records:
            if value not in self.items:
                self.reset()
                if self.s.records[value]["rejected"]:
                    self.status.current(4)
                    self.filter(pref=value)
            self.show(value)
        else:self.say("编号未找到，请输入完整编号，例如 v02_f00300",RED)
        return "break"

    def step(self,d):
        if self.cur and self.items:
            self.show(self.items[(self.items.index(self.cur)+d)%len(self.items)])

    def show(self,i):
        if not self.finish_fields():return
        self.cur=i
        self.canvas.focus_set()
        self.drag=self.preview=None
        self.adding=False
        self.marks=True
        self.zoom=1
        self.offset=(0,0)
        self.raster=None
        self.photo=None
        self.sel=-1
        if i:
            with Image.open(self.s.image(i)) as im:self.raster=im.convert("RGB")
            self.sel=next((j for j,o in enumerate(self.objects) if o["check_first"]),0 if self.objects else -1)
            self.pos.configure(text=f"{self.items.index(i)+1} / {len(self.items)}")
            r=self.rec["frame"]
            self.info.configure(text=f"{'训练' if r['split']=='train' else '验证'}  ·  {r['source_video']}  ·  {r['time_s']:.2f} s")
        else:
            self.pos.configure(text="0 / 0")
            self.info.configure(text="")
        self.jump.set(fmt(i,self.rec) if i else "")
        self.refresh()
        self.say("星号表示优先复核。按 Enter 确认本帧并保存全部待写入修改。" if i else "当前筛选已无图片，可清除筛选。")

    def refresh(self):
        self.list.delete(0,"end")
        for j,o in enumerate(self.objects):
            self.list.insert("end",f" {j+1}    {o['color_zh']}    ({o['cx']:.1f}, {o['cy']:.1f})"+("   *" if o['check_first'] else ""))
        if not self.objects:self.list.insert("end","  空场景")
        if 0<=self.sel<len(self.objects):
            self.list.selection_set(self.sel)
            self.list.see(self.sel)
            if not self.adding:self.paint=self.objects[self.sel]["class_id"]
        self.field_values(self.objects[self.sel] if self.sel>=0 else None)
        for j,b in enumerate(self.swatches):
            b.configure(bg="#496276" if j==self.paint else "#263947",relief="solid" if j==self.paint else "flat",bd=1)
        self.addbtn.configure(text="取消添加" if self.adding else "＋ 添加  A")
        rejected=self.cur and self.rec["rejected"]
        self.rejectbtn.configure(text="恢复整张图片  D" if rejected else "废弃整张图片  D",fg=GREEN if rejected else RED)
        state="已废弃" if rejected else ("已复核" if self.cur and self.rec["reviewed"] else "待复核")
        if self.cur and self.rec["modified"]:state+=" · 已修改"
        self.card.configure(text=f"{len(self.objects)} 个顶面   {state}" if self.cur else "无匹配图片",fg=RED if rejected else GREEN)
        active=[v for v in self.s.records.values() if not v["rejected"]]
        self.count.configure(text=f"已复核 {sum(r['reviewed'] for r in active)} / {len(active)}    未保存 {len(self.s.dirty)}")
        self.savebtn.configure(fg=GOLD if self.s.dirty else FG)
        self.draw()

    def track_fields(self,event=None):
        self.typed = (self.sel >= 0 and not self.drag and
                      tuple(f.get() for f in self.fields) != self.shown)
        if self.typed:
            self.say("参数尚未应用，按 Enter 应用或按 Ctrl+S 同步保存。Esc 放弃输入。",GOLD)

    def finish_fields(self):
        if not self.typed:return True
        self.apply_fields()
        return not self.typed

    def field_values(self,o):
        for field,k in zip(self.fields,GEOM):
            field.configure(state="normal")
            field.delete(0,"end")
            if o:field.insert(0,str(o[k]))
            field.configure(state="normal" if o and not self.rec["rejected"] and not self.adding else "readonly")
        self.shown=tuple(f.get() for f in self.fields)
        self.typed=False


    def choose(self,event):
        choice=self.list.curselection()
        if not self.finish_fields():return
        if choice and self.objects and choice[0]!=self.sel:
            self.sel=choice[0]
            self.canvas.focus_set()
            self.adding=False
            self.marks=True
            self.refresh()

    def apply_fields(self,event=None):
        if self.sel<0 or not self.editable():return "break"
        try:
            vals=[float(field.get()) for field in self.fields]
            if not all(math.isfinite(v) for v in vals):raise ValueError
            old=self.objects[self.sel]
            o=ellipse(*vals,old["class_id"])
            if not valid(o):
                self.say("输入超出图像范围或半轴小于 2 像素，请修正或按 Esc 放弃。",RED)
                return "break"
            o["check_first"]=old["check_first"]
            self.replace(o)
            self.canvas.focus_set()
        except ValueError:self.say("请输入有限数字，半轴至少为 2 像素。",RED)
        return "break"

    def editable(self):
        if not self.cur:return False
        if self.rec["rejected"]:
            self.say("请按 D 恢复图片后编辑。",GOLD)
            return False
        return True

    def replace(self,o):
        if not valid(o):
            self.say("轮廓超出原图或半轴小于 2 像素，未应用。",RED)
            self.refresh()
            return
        data=deepcopy(self.objects)
        if self.adding:
            data.append(o)
            self.sel=len(data)-1
            self.adding=False
        else:
            if all(o[k]==data[self.sel][k] for k in (*GEOM,"class_id")):
                self.refresh()
                return
            data[self.sel]=o
        self.s.change(self.cur,data)
        self.marks=True
        self.refresh()
        self.say("修改已暂存。Ctrl+S 写入全部更改，Enter 同时确认当前帧。",GOLD)

    def recolor(self,c):
        if not self.editable() or not self.finish_fields():return
        self.canvas.focus_set()
        self.paint=c
        if self.sel<0 or self.adding:
            self.refresh()
            return
        o=self.objects[self.sel].copy()
        set_color(o,c)
        self.replace(o)

    def add(self):
        if not self.editable() or not self.finish_fields():return
        if self.adding:
            self.cancel()
            return
        self.canvas.focus_set()
        self.marks=self.adding=True
        self.refresh()
        self.say("添加模式    选择颜色，在顶面中心按住左键，向外拖出半径。松开后可再调整半轴。",GREEN)

    def delete(self):
        if not self.editable() or self.sel<0:return
        data=deepcopy(self.objects)
        data.pop(self.sel)
        self.sel=min(self.sel,len(data)-1)
        self.adding=False
        self.s.change(self.cur,data)
        self.refresh()
        self.say("目标已删除。空标签会作为负样本保留。Ctrl+Z 可撤销。",GOLD)

    def discard(self):
        if not self.cur:return
        self.cancel()
        self.s.change(self.cur,discard=True)
        self.refresh()
        self.say("已标记废弃，保存后移出数据集，可从“已废弃”恢复。" if self.rec["rejected"]
                 else "已标记恢复，保存后重新纳入数据集。",GOLD)

    def undo(self):
        if self.typed or self.drag:
            self.cancel()
            return
        self.cancel()
        i=self.s.undo()
        if not i:
            self.say("本次打开以来没有可撤销的操作。")
            return
        if i not in self.items:
            self.reset()
            if self.s.records[i]["rejected"]:
                self.status.current(4)
                self.filter(pref=i)
        self.show(i)
        self.say("已撤销上一步。若撤销了已保存的修改，请再按 Ctrl+S。")

    def save(self,advance=False):
        if not self.finish_fields():return False
        if self.drag:
            self.say("请先松开鼠标或按 Esc 取消当前操作。",GOLD)
            return False
        if not self.s.dirty:
            self.say("当前没有未保存的修改。")
            return True
        target=self.cur
        if advance and target and self.items:
            target=self.items[(self.items.index(target)+1)%len(self.items)]
        count=len(self.s.dirty)
        self.root.configure(cursor="watch")
        self.root.update_idletasks()
        try:
            self.s.save(target)
        except Exception as e:
            messagebox.showerror("保存失败",str(e),parent=self.root)
            return False
        finally:self.root.configure(cursor="")
        self.filter(pref=target)
        self.say(f"已同步保存 {count} 张图片的更改。重新打开或刷新 review.html 可查看。" if self.cur else
                 "已保存，当前筛选已完成。可清除筛选查看全部图片。",GREEN)
        return True

    def confirm(self):
        if not self.cur or self.drag or not self.finish_fields():return
        if not self.rec["rejected"]:
            self.s.change(self.cur,review=True)
        if self.s.dirty:self.save(advance=True)
        else:self.step(1)

    def close(self):
        if self.s.dirty or self.typed:
            ans=messagebox.askyesnocancel("未保存的修改","有未写入的修改，是否保存后退出？",parent=self.root)
            if ans is None or (ans and not self.save()):return
        self.root.destroy()

    def cancel(self):
        self.adding=False
        self.drag=self.preview=None
        self.canvas.focus_set()
        self.refresh()
        self.say("已取消当前操作。")

    def toggle(self):
        self.marks=not self.marks
        self.draw()

    def magnify(self,z):
        self.zoom=min(5,max(1,z))
        if self.zoom==1:self.offset=(0,0)
        elif self.sel>=0:
            o=self.objects[self.sel]
            self.offset=((319.5-o["cx"])*self.zoom*self.base,(239.5-o["cy"])*self.zoom*self.base)
        self.draw()

    def pan_start(self,e):
        self.anchor=(e.x,e.y,*self.offset)

    def pan(self,e):
        x,y,a,b=self.anchor
        self.offset=(a+e.x-x,b+e.y-y)
        self.draw()

    def point(self,x,y):
        return self.origin[0]+x*self.scale,self.origin[1]+y*self.scale

    def pixel(self,e):
        return (e.x-self.origin[0])/self.scale,(e.y-self.origin[1])/self.scale

    def draw(self):
        c=self.canvas
        w,h=c.winfo_width(),c.winfo_height()
        if w<5 or h<5:return
        c.delete("all")
        if self.raster is None:
            c.create_text(w/2,h/2,text="没有符合筛选条件的图片",fill=MUTED,font=(FONT,14))
            return
        self.base=min(w/640,h/480)
        self.scale=s=self.base*self.zoom
        limits=[max(0,(n*s-m)/2) for n,m in ((640,w),(480,h))]
        self.offset=tuple(min(mx,max(-mx,val)) for mx,val in zip(limits,self.offset))
        ox,oy=(w-640*s)/2+self.offset[0],(h-480*s)/2+self.offset[1]
        self.origin=(ox+s/2,oy+s/2)
        key=(self.cur,w,h,s,ox,oy)
        if self.photo is None or self.imagekey!=key:
            img=self.raster.transform((w,h),Image.Transform.AFFINE,(1/s,0,-ox/s,0,1/s,-oy/s),
                                      resample=Image.Resampling.BILINEAR,fillcolor="#080e15")
            self.photo=ImageTk.PhotoImage(img)
            self.imagekey=key
        c.create_image(0,0,image=self.photo,anchor="nw")
        self.overlay()

    def overlay(self):
        c=self.canvas
        c.delete("mark")
        self.handles=[]
        if not self.marks or not self.cur:return
        obs=list(self.objects)
        pick=self.sel
        if self.preview:
            if self.adding:
                pick=len(obs)
                obs.append(self.preview)
            else:obs[pick]=self.preview
            self.field_values(self.preview)
        for j,o in enumerate(obs):
            active=j==pick
            hue=RED if not valid(o) else GREEN if active else "#f2f6fd"
            pts=polygon(o)*self.scale+self.origin
            coords=pts.ravel().tolist()+pts[0].tolist()
            for width,color in ((4,"#162333"),(2,hue)):
                c.create_line(*coords,fill=color,width=width,tags="mark")
            x,y=self.point(o["cx"],o["cy"])
            for width,color in ((4,BG),(2,GOLD)):
                c.create_line(x-8,y,x+8,y,width=width,fill=color,tags="mark")
                c.create_line(x,y-8,x,y+8,width=width,fill=color,tags="mark")
            x1,y1=pts.min(axis=0)
            tx,ty=max(1,x1),max(1,y1-23)
            c.create_rectangle(tx,ty,tx+79,ty+21,fill=BG,outline="",tags="mark")
            c.create_text(tx+5,ty+10,anchor="w",text=f"{j+1}  {o['color_zh']}",fill=COLORS[o["class_id"]],font=(FONT,9),tags="mark")
            if active and not self.adding:
                for k,kind in [(0,"a"),(48,"a"),(24,"b"),(72,"b")]:
                    u,v=pts[k]
                    self.handles.append((kind,u,v))
                    c.create_rectangle(u-5,v-5,u+5,v+5,outline=BG,width=2,fill=GREEN,tags="mark")
                u,v=pts[72]
                t=math.radians(o["angle_deg"])
                ex,ey=u+29*math.sin(t),v-29*math.cos(t)
                c.create_line(u,v,ex,ey,width=2,fill=GOLD,tags="mark")
                c.create_oval(ex-6,ey-6,ex+6,ey+6,fill=GOLD,outline=BG,width=2,tags="mark")
                self.handles.append(("turn",ex,ey))
        if self.rec["rejected"]:
            c.create_text(c.winfo_width()/2,35,text="已标记废弃 · 按 D 恢复",fill=RED,font=(FONT,16,"bold"),tags="mark")

    def hit(self,e):
        x,y=self.pixel(e)
        choices=[]
        for j,o in enumerate(self.objects):
            t=math.radians(o["angle_deg"])
            dx,dy=x-o["cx"],y-o["cy"]
            dis=math.hypot((dx*math.cos(t)+dy*math.sin(t))/o["a"],
                           (dy*math.cos(t)-dx*math.sin(t))/o["b"])
            if dis<=1.12:choices.append((dis,j))
        return min(choices)[1] if choices else -1

    def press(self,e):
        if not self.finish_fields():return
        self.canvas.focus_set()
        if not self.editable() or not self.marks:return
        x,y=self.pixel(e)
        if self.adding:
            if 0<=x<640 and 0<=y<480:self.drag=("new",x,y,None)
            return
        kind=next((key for key,u,v in self.handles if math.hypot(e.x-u,e.y-v)<10),None)
        if not kind:
            self.sel=self.hit(e)
            self.refresh()
            if self.sel<0:return
            kind="move"
        self.drag=(kind,x,y,self.objects[self.sel].copy())

    def motion(self,e):
        if not self.drag:return
        kind,sx,sy,o=self.drag
        x,y=self.pixel(e)
        if kind=="new":
            radius=max(2,math.hypot(x-sx,y-sy))
            self.preview=ellipse(sx,sy,radius,radius,0,self.paint)
        elif kind=="move":
            self.preview=convert(o,kind,x-sx,y-sy)
        else:self.preview=convert(o,kind,x-o["cx"],y-o["cy"])
        self.overlay()

    def release(self,e):
        if not self.drag:return
        if self.preview:self.motion(e)
        o=self.preview
        self.drag=self.preview=None
        if o:self.replace(o)
        elif self.adding:self.say("请按住左键，从圆心向外拖动画出圆。",GOLD)

    def menu(self,e):
        if not self.editable() or not self.finish_fields():return
        j=self.hit(e)
        if j<0:return
        self.adding=False
        self.sel=j
        self.refresh()
        menu=tk.Menu(self.root,tearoff=False)
        for n,name in enumerate(CN):
            menu.add_command(label=name,command=lambda k=n:self.recolor(k))
        try:menu.tk_popup(e.x_root,e.y_root)
        finally:menu.destroy()

    def wheel(self,e):
        if not self.cur or self.drag or not self.finish_fields():return
        if e.state&4:
            self.magnify(self.zoom*(1.25 if e.delta>0 else .8))
        elif self.sel>=0 and not self.adding and self.marks and self.editable():
            o=self.objects[self.sel]
            delta=(.25 if e.state&1 else 1)*(1 if e.delta>0 else -1)
            self.replace(convert(o,"scale",1+delta/o["a"],0))


def main():
    parser=argparse.ArgumentParser(description="物料顶面标注修正")
    parser.add_argument("--dataset",type=type(DEFAULT),default=DEFAULT)
    args=parser.parse_args()
    root=tk.Tk()
    root.withdraw()
    store=None
    try:
        store=Store(args.dataset)
        Editor(root,store)
        root.deiconify()
        root.mainloop()
    except Exception as e:
        messagebox.showerror("无法启动编辑器",str(e),parent=root)
        raise
    finally:
        if store:store.lock.close()


if __name__=="__main__":
    main()

