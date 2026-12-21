"""Interactive local credential handoff. No credentials are printed or logged."""

import sys
from pathlib import Path
import tkinter as tk
from tkinter import ttk
import webbrowser

sys.path.insert(0, str(Path(__file__).resolve().parent))
from search_credentials import configured, save


def main():
    app = tk.Tk()
    app.title('Codex · 百度搜索与 Tavily 授权')
    app.resizable(False, False)
    app.option_add('*Font', ('Microsoft YaHei UI', 10))
    frame = ttk.Frame(app, padding=22)
    frame.pack(fill='both', expand=True)
    ttk.Label(frame, text='连接两个公开检索服务', font=('Microsoft YaHei UI', 16, 'bold')).pack(anchor='w')
    ttk.Label(frame, text='请在官方账号控制台创建或复制 API Key。\n密钥只保存在本机 Windows 用户加密凭据库，无需发到聊天。', justify='left').pack(anchor='w', pady=(6, 14))
    entries, statuses = {}, {}
    def store(provider):
        value = entries[provider].get()
        entries[provider].delete(0, 'end')
        if not value:
            statuses[provider].configure(text='请填入 API Key。')
            return
        try:
            save(provider, value)
        except Exception:
            statuses[provider].configure(text='保存失败，请检查密钥格式与本机权限。')
            return
        statuses[provider].configure(text='已加密保存，等待实际接口验证。')

    for provider, title, url in (
        ('baidu', '百度千帆 · API Key', 'https://cloud.baidu.com/doc/qianfan/s/nmweljpt3'),
        ('tavily', 'Tavily · API Key', 'https://app.tavily.com/'),
    ):
        group = ttk.LabelFrame(frame, text=title, padding=10)
        group.pack(fill='x', pady=5)
        ttk.Button(group, text='打开官方接入页面 ↗', command=lambda u=url: webbrowser.open(u)).pack(anchor='e')
        entry = ttk.Entry(group, width=48, show='●', exportselection=False)
        entry.pack(fill='x', pady=5)
        entries[provider] = entry
        if provider == 'baidu':
            ttk.Label(group, text='搜索每日50次、每月1,500次，抓取另有每日50次本机上限；账户赠送额度与后付费状态请在控制台核对。',
                      wraplength=440).pack(anchor='w', pady=(0, 5))
        ttk.Button(group, text='加密保存', command=lambda p=provider: store(p)).pack(anchor='e')
        status = ttk.Label(group, text='已存在本机凭据' if configured(provider) else '尚未保存')
        status.pack(anchor='w', pady=(5, 0))
        statuses[provider] = status
    ttk.Label(frame, text='保存后可关闭窗口。接下来将通过 PSM 的额度与限频管理发起少量测试。', wraplength=470).pack(anchor='w', pady=(12, 6))
    ttk.Button(frame, text='关闭', command=app.destroy).pack(anchor='e')
    app.update_idletasks()
    app.geometry('+%d+%d' % ((app.winfo_screenwidth() - app.winfo_reqwidth()) // 2,
                            (app.winfo_screenheight() - app.winfo_reqheight()) // 2))
    app.attributes('-topmost', True)
    app.after(1200, lambda: app.attributes('-topmost', False))
    app.mainloop()


if __name__ == '__main__':
    main()
