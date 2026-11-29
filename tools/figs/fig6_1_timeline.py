#!/usr/bin/env python3
# 图 6-1：一次同步调用的时间线（统一样式见 plotfig.py）。
# 数据：data/04_schedule/d1b_stages.txt（A 组 c512 L16、L384 各阶段中位数）。
from plotfig import Plot, K, AXIS, SUB, GRID, C_GREEN, C_ORANGE, C_RED

WHITE = '#ffffff'
GREEN_F = C_GREEN[1]
HOST_HI = C_ORANGE[1]
RED_S = C_RED[0]

LANES = ['用户线程', '内核驱动', 'ANE 固件', 'ANE']
STAGE_LANE = ['ANE 固件', '内核驱动', '内核驱动', '内核驱动', '用户线程', '用户线程']

CASES = [
    ('(a) 16 层', 30.8, 49.4, [7.4, 22.3, 7.5, 20.9, 81.2, 7.0], None),
    ('(b) 384 层', 30.8, 1262.0, [19.9, 17.6, 11.4, 105.5, 157.0, 7.8], 88.0),
]

p = Plot(800, 444)
p.panel(4, 8, 792, 396)

X_PLOT = 104
W_PLOT = 672
XR = (-125, 355)                   # 定量横轴范围 (µs)，t >= 0 严格按比例，t < 0 展示提交与任务
TICKS = [0, 50, 100, 150, 200, 250, 300, 350]
BAR_H = 21


def draw_panel(y_top, title, sub, task, stages, brk, show_xlabel=False):
    h_plot = 124
    ax = p.axes(
        x=X_PLOT, y=y_top, w=W_PLOT, h=h_plot,
        xr=XR, yr=(-0.5, 3.5),
        xticks=TICKS,
        yticks=[0, 1, 2, 3],
        yticklabels=list(reversed(LANES)),
        xgrid=True, ygrid=True,
        xlabel='任务结束后 (µs)' if show_xlabel else None,
        title=title, title_x=18,
    )

    # t = 0（ANE 任务结束）对齐竖虚线
    x0 = ax.X(0)
    p.raw(f'<line x1="{x0:.1f}" y1="{y_top}" x2="{x0:.1f}" y2="{y_top + h_plot}" '
          f'stroke="{SUB}" stroke-width="1.3" stroke-dasharray="4 3"/>')
    if not show_xlabel:
        p.text(x0, y_top - 8, 't = 0', 13, SUB, 'middle', 600)

    def lane_y(lane_name):
        idx = 3 - LANES.index(lane_name)
        return ax.Y(idx)

    def seg(lane_name, t_start, duration, fill, label='', dashed=False):
        yc = lane_y(lane_name)
        x1, x2 = ax.X(t_start), ax.X(t_start + duration)
        y = yc - BAR_H / 2
        da = ' stroke-dasharray="4 3"' if dashed else ''
        p.raw(f'<rect x="{x1:.1f}" y="{y:.1f}" width="{max(1.5, x2 - x1):.1f}" height="{BAR_H}" '
              f'fill="{fill}" stroke="{AXIS}" stroke-width="0.9"{da}/>')
        if label:
            p.text((x1 + x2) / 2, yc + 4.5, label, 13, K, 'middle', 600)

    # t <= 0：提交与 ANE 任务
    vis_task = brk if brk else task
    seg('内核驱动', -vis_task - sub, sub, WHITE, '≈31', dashed=True)

    if brk:
        yc = lane_y('ANE')
        y = yc - BAR_H / 2
        x1, x2 = ax.X(-vis_task), ax.X(0)
        p.raw(f'<rect x="{x1:.1f}" y="{y:.1f}" width="{x2 - x1:.1f}" height="{BAR_H}" '
              f'fill="{GREEN_F}" stroke="{AXIS}" stroke-width="0.9"/>')
        bx = x1 + 26
        p.raw(f'<rect x="{bx - 4:.1f}" y="{y - 1.5:.1f}" width="8" height="{BAR_H + 3}" fill="{WHITE}"/>')
        for dx in (-3.5, 3.0):
            p.raw(f'<line x1="{bx + dx - 2.5:.1f}" y1="{y + BAR_H + 2:.1f}" '
                  f'x2="{bx + dx + 2.5:.1f}" y2="{y - 2:.1f}" stroke="{AXIS}" stroke-width="1.2"/>')
        p.text((bx + 6 + x2) / 2, yc + 4.5, f'{task:.0f}', 13, K, 'middle', 600)
    else:
        seg('ANE', -vis_task, vis_task, GREEN_F, f'{task:.0f}')

    # t >= 0：任务结束后的各阶段
    cur = 0.0
    for i, (d, ln) in enumerate(zip(stages, STAGE_LANE)):
        is_hi = i in (3, 4)
        seg(ln, cur, d, HOST_HI if is_hi else WHITE, f'{d:.0f}' if is_hi else '')
        cur += d

    # 末端总耗时
    total_after = sum(stages)
    yc_user = lane_y('用户线程')
    p.text(ax.X(cur) + 8, yc_user + 4.5, f'+{total_after:.0f} µs', 13.5, RED_S, 'start', 600)


draw_panel(42, *CASES[0], show_xlabel=False)
draw_panel(218, *CASES[1], show_xlabel=True)

# 底部统一白底居中图例（与 fig13-1 / fig10-3 一致）
LY = 422
items = [
    (WHITE, True, '提交'),
    (GREEN_F, False, 'ANE 任务'),
    (HOST_HI, False, '完成 / 返回'),
    (WHITE, False, '其余'),
]
parts = []
for fill, dashed, lab in items:
    da = ' stroke-dasharray="3 2"' if dashed else ''
    ic = (f'<svg xmlns="http://www.w3.org/2000/svg" width="20" height="14" viewBox="0 0 20 14">'
          f'<rect x="1" y="1.5" width="18" height="11" rx="1.5" fill="{fill}" stroke="{AXIS}" stroke-width="1"{da}/></svg>')
    parts.append(f'<span style="display:flex;align-items:center;gap:7px">{ic}<span>{lab}</span></span>')
p.raw(f'<foreignObject x="0" y="{LY - 14}" width="800" height="28"><div xmlns="http://www.w3.org/1999/xhtml" '
      f'style="display:flex;justify-content:center;gap:42px;align-items:center;height:28px;'
      f'font-family:Arial,\'Helvetica Neue\',\'PingFang SC\',sans-serif;font-size:13.5px;color:{K}">'
      + ''.join(parts) + '</div></foreignObject>')

print(p.save('fig6-1_call_timeline'))
