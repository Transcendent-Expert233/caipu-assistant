"""One task's LightField output lease, used only on the Automation owner thread."""
import os
import tempfile
from pathlib import Path
from uuid import uuid4

FIELDS = (("directory",("FileNameGenerationDirectory",)),("name",("FileNameGenerationBaseFileName","FileNameGenerationFileName")),
          ("date",("FileNameGenerationAttachDate",)),("time",("FileNameGenerationAttachTime",)),
          ("increment",("FileNameGenerationAttachIncrement",)))

def require_idle(experiment):
    try:
        running = experiment.IsRunning
        # Python.NET normally unboxes System.Boolean to bool. Never accept a
        # string, integer or arbitrary object's truthiness as an idle witness.
        if type(running) is not bool:
            try:
                from System import Boolean
                if not isinstance(running,Boolean):
                    raise ValueError("运行状态不是布尔值")
                running = bool(running.Equals(Boolean(True)))
            except (ImportError,TypeError,AttributeError):
                raise ValueError("状态值无效")
        if running:
            raise RuntimeError("LightField 正在采集。请等待当前采集结束，再重试；不会中断手动 Run。")
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError("无法确认 LightField 空闲，请核查 LightField 状态并重试。") from exc

def same(key, left, right):
    if key == "directory":
        return os.path.normcase(os.path.normpath(str(left))) == os.path.normcase(os.path.normpath(str(right)))
    if key in ("date","time","increment"):
        return str(left).casefold()==str(right).casefold()
    return str(left)==str(right)

def writable_dir(value):
    try:
        path=Path(str(value))
        if not path.is_absolute() or not path.is_dir() or ".caipu-capture" in {p.lower() for p in path.parts}:
            return False
        with tempfile.TemporaryFile(dir=path):
            pass
        return True
    except (ValueError,OSError):
        return False

class OutputSession:
    def __init__(self, controller, task):
        self.exp=controller.experiment
        self.task=task
        self.keys={}
        self.original={}
        self.last={}
        self.stages=[]
        self.notice=""
        self.pending=False
        require_idle(self.exp)
        for name,aliases in FIELDS:
            for alias in aliases:
                key=getattr(controller.ExperimentSettings,alias,None)
                if key is not None and self.exp.Exists(key):
                    value=self.exp.GetValue(key)
                    if value is None or name in ("date","time","increment") and str(value).lower() not in ("true","false"):
                        raise ValueError("无法读取 LightField 输出设置："+alias+"；未修改设置。")
                    self.keys[name]=key;self.original[name]=value;break
            if name in ("directory","name") and name not in self.keys:
                raise ValueError("实验不支持读取必要的保存目录/基础名，未修改设置。")
        self.target=dict(self.original)
        if not writable_dir(self.original["directory"]):
            # Use a NEW, stable, local manual folder, never formal project data. Auto-increment
            # is mandatory on this recovery path; absent support requires an explicit user choice.
            if "increment" not in self.keys:
                raise ValueError("原手动保存目录无效且不能确保文件递增。请先在 LightField 选择有效目录和命名规则。")
            from System import Boolean, String
            home=Path(os.getenv("LOCALAPPDATA") or Path.home())/"CaipuAssistant"/"ManualRuns"
            dest=home/uuid4().hex
            dest.mkdir(parents=True,exist_ok=False)
            if not writable_dir(dest):
                raise ValueError("手动保存目录不可写。请先在 LightField 选择可写目录。")
            self.target.update(directory=String(str(dest)),name=String("manual"),increment=Boolean(True))
            self.notice=f"原 LightField 保存目录无效；手动 Run 将使用 {dest}，文件名 manual 并自动递增。"
        require_idle(self.exp)

    def check(self, controller):
        if not controller.is_connected or controller.experiment is not self.exp:
            raise RuntimeError("LightField 会话已改变，不能操作旧实验的设置。")
        require_idle(self.exp)

    def remember_stage(self,stage,created_parent):
        p=Path(stage)
        # Only caller-created, uniquely named leaves; capture identity against replacement.
        self.stages.append((p,p.stat().st_ino,p.parent.stat().st_ino if created_parent else None))

    def set(self,controller,directory,base,*,parking=False,guard=None):
        from System import Boolean, String
        desired=dict(directory=String(str(directory)),name=String(str(base)),date=Boolean(False),time=Boolean(False),increment=Boolean(parking))
        for name,key in self.keys.items():
            if guard:guard()
            self.check(controller)
            before=self.exp.GetValue(key)
            expected=self.last.get(name,self.original[name])
            if not same(name,before,expected):
                raise RuntimeError("检测到输出设置被其他操作改变；不会覆盖："+name)
            if not same(name,before,desired[name]):
                self.check(controller)
                if guard:guard()
                self.last[name]=desired[name]  # before SetValue: a partial write can throw.
                self.exp.SetValue(key,desired[name])
                if not same(name,self.exp.GetValue(key),desired[name]):
                    raise RuntimeError("暂存输出设置写后读回不符："+name)
        self.check(controller)

    def confirm(self,controller,directory,base,*,parking=False):
        self.check(controller)
        for name,key in self.keys.items():
            expected={"directory":directory,"name":base,"increment":parking}.get(name,False)
            if not same(name,self.exp.GetValue(key),expected):
                raise RuntimeError("当前输出设置与本程序暂存请求不一致，拒绝采谱或认领文件。")
        self.check(controller)

    def restore(self,controller):
        target_values=dict(self.target)
        retry=self.pending
        adopted=False
        self.pending=True
        self.check(controller)
        if not writable_dir(self.target["directory"]):
            # Do not silently select a replacement if a previously valid disk
            # disappears. On retry accept the user's complete, independently
            # readable manual configuration, without writing even one SDK field.
            fallback_text=("原保存目录已不可写。可使原目录重新可用，或在 LightField 手动选择可写的非暂存目录，"
                           "将基名及命名选项恢复到快照中的值，再重试。快照："+
                           "，".join(f"{k}={v}" for k,v in self.target.items() if k!="directory"))
            observed={k:self.exp.GetValue(key) for k,key in self.keys.items()}
            self.check(controller)
            if (not retry or not writable_dir(observed["directory"]) or
                any(not same(k,observed[k],v) for k,v in self.target.items() if k!="directory")):
                raise RuntimeError(fallback_text)
            # Recheck all values: an external change while validating isn't consent.
            if any(not same(k,self.exp.GetValue(key),observed[k]) for k,key in self.keys.items()):
                raise RuntimeError("复核期间用户设置又已变化，未覆盖。"+fallback_text)
            self.check(controller)
            adopted=True
            target_values["directory"]=observed["directory"]
            self.notice="已保留手动选择的可写目录："+str(observed["directory"])+"；已核对原基名及命名选项，未改写设置。"
        # Restore name and options first and directory LAST, avoiding manual Run in the
        # user's original directory with our temporary capture name.
        for name in (*[n for n in self.keys if n!="directory"],"directory"):
            key=self.keys[name]; target=target_values[name]
            self.check(controller);cur=self.exp.GetValue(key)
            if same(name,cur,target):continue
            if adopted:
                raise RuntimeError("用户手动确认的配置又已变化；未改写，请重新核对。")
            if not (same(name,cur,self.original[name]) or name in self.last and same(name,cur,self.last[name])):
                raise RuntimeError("该设置在任务外被更改，未覆盖："+name+"。请核对并手动恢复原值后重试。")
            self.check(controller);self.exp.SetValue(key,target)
            if not same(name,self.exp.GetValue(key),target):
                raise RuntimeError("恢复读回不符："+name)
        for n,k in self.keys.items():
            if not same(n,self.exp.GetValue(k),target_values[n]):
                raise RuntimeError("恢复后核查失败："+n)
        self.check(controller)
        # Delete only known, empty, unchanged leaf directories, after verifying the SDK
        # no longer references a stage. Nothing is recursively removed.
        parents=set()
        for p,inode,parent_inode in self.stages:
            if parent_inode is not None:parents.add((p.parent,parent_inode))
            try:
                self.check(controller)
                if same("directory",self.exp.GetValue(self.keys["directory"]),p):continue
                if p.stat().st_ino==inode and not p.is_symlink():p.rmdir()
            except OSError:pass
        for p,inode in parents:
            try:
                if p.stat().st_ino==inode and not p.is_symlink():p.rmdir()
            except OSError:pass
        return self.notice or "LightField 手动保存设置已恢复并读回核对。"
