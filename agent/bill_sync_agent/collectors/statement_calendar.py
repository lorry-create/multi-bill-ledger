"""DOM detection for visible statement calendar controls."""

# A calendar is identified by both its month caption and its run of days in that month.
# Choose the contiguous 1..N sequence, since this widget also renders adjacent-month cells.
CALENDAR_PANEL = r"""({ target, day, expected }) => {
    const visible = el => el.getClientRects().length > 0 && getComputedStyle(el).visibility === 'visible';
    const chineseMonths = ['一','二','三','四','五','六','七','八','九','十','十一','十二'];
    const readCaption = el => {
        const text = (el.innerText ?? '').trim();
        const numeric = text.match(/^(\d{4})\s*年\s*(1[0-2]|0?[1-9])\s*月$/);
        if (numeric) return {year: +numeric[1], month: +numeric[2], legacy: false};
        const legacy = text.match(/^([一二三四五六七八九十]+)\s*月\s*(\d{4})$/);
        if (!legacy) return null;
        const month = chineseMonths.indexOf(legacy[1]) + 1;
        return month ? {year: +legacy[2], month, legacy: true} : null;
    };
    const captions = [...document.querySelectorAll('span,div,td,th,caption,header,strong,b,p,h2,h3,label')]
        .filter(el => visible(el) && readCaption(el) && ![...el.children].some(readCaption));
    const panels = [];
    for (const caption of captions) {
        const {year, month, legacy} = readCaption(caption);
        const monthIndex = year * 12 + month - 1;
        const length = new Date(Date.UTC(year, month, 0)).getUTCDate();
        for (let pane = caption.parentElement; pane && pane !== document.body; pane = pane.parentElement) {
            const dayNumber = el => /^(?:[1-9]|[12]\d|3[01])$/.test((el.innerText ?? '').trim());
            const cells = [...pane.querySelectorAll('td,button,a,[role=gridcell],li,span,div,em,i,b,strong')].filter(el =>
                visible(el) && dayNumber(el) && ![...el.children].some(child => visible(child) && dayNumber(child)));
            const starts = cells.map((cell, index) => +cell.innerText === 1 ? index : -1).filter(index => index >= 0
                && cells.slice(index, index + length).length === length
                && cells.slice(index, index + length).every((cell, offset) => +cell.innerText === offset + 1));
            if (starts.length !== 1) continue;
            const grid = cells.slice(starts[0], starts[0] + length);
            const first = grid[0].getBoundingClientRect(), eighth = grid[7].getBoundingClientRect();
            const title = caption.getBoundingClientRect(), box = pane.getBoundingClientRect();
            if (first.top < title.bottom - 2 || eighth.top <= first.top || box.width > 620 || box.height > 660) continue;
            let control = grid[day - 1] ?? null;
            if (monthIndex !== target) {
                const center = (title.left + title.right) / 2;
                const nav = [...pane.querySelectorAll('button,a,[role=button],[onclick],span,div,td,th,i,img,svg,input[type=button]')]
                    .filter(el => visible(el) && !el.contains(caption))
                    .filter(el => {
                        const rect = el.getBoundingClientRect(), x = (rect.left + rect.right) / 2;
                        if ((monthIndex > target ? x >= center - 25 : x <= center + 25)
                            || rect.top >= first.top || rect.bottom <= title.top
                            || !rect.width || rect.width > 85 || rect.height > 60) return false;
                        const hint = [el.id, el.getAttribute('class'), el.getAttribute('title'), el.getAttribute('aria-label')].join(' ');
                        const style = getComputedStyle(el);
                        return el.matches('button,a,[role=button],[onclick],img,svg,input[type=button]')
                            || style.cursor === 'pointer' || style.backgroundImage !== 'none'
                            || /prev|next|left|right|arrow|上[一個个]?月|下[一個个]?月/i.test(hint);
                    });
                const buttons = nav.filter(el => !nav.some(parent => parent !== el && parent.contains(el)));
                const monthArrow = monthIndex > target ? /^[<‹]$/ : /^[>›]$/;
                const monthButtons = legacy
                    ? buttons.filter(el => monthArrow.test((el.innerText ?? '').trim()))
                    : buttons;
                control = monthButtons.length === 1 ? monthButtons[0] : null;
            }
            panels.push({ monthIndex, control });
            break;
        }
    }
    if (panels.length !== 1 || (expected !== null && panels[0].monthIndex !== expected) || !panels[0].control) return null;
    return panels[0];
}"""
