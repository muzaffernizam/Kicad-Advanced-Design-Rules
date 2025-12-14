import pcbnew
import wx
import wx.grid
import random
import string
import csv
import json
import os
import math

_main_dialog = None

# --- GELİŞMİŞ GEOMETRİ FONKSİYONLARI ---
def to_mm(val): return pcbnew.ToMM(val)
def from_mm(val): return pcbnew.FromMM(val)

def dist_sq(p1, p2):
    return (p1.x - p2.x)**2 + (p1.y - p2.y)**2

def dist_segment_to_point(p, a, b):
    # Bir P noktasının AB doğru parçasına olan en kısa mesafesi (Karesi alınmış değil, gerçek mesafe)
    l2 = dist_sq(a, b)
    if l2 == 0: return math.sqrt(dist_sq(p, a))
    t = ((p.x - a.x) * (b.x - a.x) + (p.y - a.y) * (b.y - a.y)) / l2
    t = max(0, min(1, t))
    proj = pcbnew.VECTOR2I(int(a.x + t * (b.x - a.x)), int(a.y + t * (b.y - a.y)))
    return math.sqrt(dist_sq(p, proj))

def check_collision(item1, item2, limit_mm):
    # İki parça arasındaki kenardan-kenara mesafeyi hesaplar
    # Eğer mesafe < limit_mm ise True (İhlal) döner.
    
    t1, w1, pos1, _ = get_item_info(item1)
    t2, w2, pos2, _ = get_item_info(item2)
    
    radius1 = w1 / 2.0
    radius2 = w2 / 2.0
    limit_iu = from_mm(limit_mm) # Internal Units
    min_center_dist = radius1 + radius2 + limit_iu
    
    dist = 0
    
    # 1. TRACK vs TRACK
    if t1 == "Track" and t2 == "Track":
        # Basitleştirilmiş: Uç noktalar arası mesafe kontrolü (Hız için)
        # Gerçek segment-segment testi çok daha ağırdır.
        d1 = dist_segment_to_point(pos2, item1.GetStart(), item1.GetEnd())
        d2 = dist_segment_to_point(item2.GetEnd(), item1.GetStart(), item1.GetEnd())
        dist = min(d1, d2)

    # 2. TRACK vs NOKTA (Pad/Via)
    elif t1 == "Track":
        dist = dist_segment_to_point(pos2, item1.GetStart(), item1.GetEnd())
    elif t2 == "Track":
        dist = dist_segment_to_point(pos1, item2.GetStart(), item2.GetEnd())
        
    # 3. NOKTA vs NOKTA (Pad/Via vs Pad/Via)
    else:
        dist = math.sqrt(dist_sq(pos1, pos2))
        
    # Kenardan Kenara Boşluk = Merkez Mesafesi - Yarıçaplar
    clearance = dist - (radius1 + radius2)
    
    return clearance < limit_iu, to_mm(clearance)

def get_item_info(item):
    """Objenin tipini, genişliğini ve pozisyonunu döndürür."""
    itype = "Unknown"
    width = 0
    pos = pcbnew.VECTOR2I(0,0)
    net = item.GetNetname() or "<NO NET>"
    
    if isinstance(item, pcbnew.PCB_TRACK):
        itype = "Via" if item.GetClass() == "PCB_VIA" else "Track"
        width = item.GetWidth()
        pos = item.GetStart() # Track için sadece bir uç referans alınır (geometride start/end kullanılır)
    elif isinstance(item, pcbnew.PAD):
        attr = item.GetAttribute()
        if attr == pcbnew.PAD_ATTRIB_SMD: itype = "SMD Pad"
        elif attr == pcbnew.PAD_ATTRIB_PTH: itype = "TH Pad"
        elif attr == pcbnew.PAD_ATTRIB_NPTH: itype = "Hole"
        else: itype = "TH Pad"
        # Pad genişliği (en kısa kenar)
        width = min(item.GetSize().x, item.GetSize().y)
        pos = item.GetPosition()
    # Zone desteği eklenebilir (Poly)
        
    return itype, width, pos, net

# --- ARAYÜZ BİLEŞENLERİ ---
class SectionHeader(wx.Panel):
    def __init__(self, parent, text):
        wx.Panel.__init__(self, parent, size=(-1, 25))
        self.SetBackgroundColour(wx.Colour(200, 200, 200)) 
        sizer = wx.BoxSizer(wx.HORIZONTAL)
        lbl = wx.StaticText(self, label=text); lbl.SetForegroundColour(wx.BLACK)
        font = lbl.GetFont(); font.SetWeight(wx.FONTWEIGHT_BOLD); lbl.SetFont(font)
        sizer.Add(lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 10); self.SetSizer(sizer)

class ClearanceGraphic(wx.Panel):
    def __init__(self, parent):
        wx.Panel.__init__(self, parent, size=(300, 110))
        self.SetBackgroundColour(wx.Colour(50, 50, 50)); self.Bind(wx.EVT_PAINT, self.on_paint)
    def on_paint(self, event):
        dc = wx.PaintDC(self); gc = wx.GraphicsContext.Create(dc)
        if gc:
            orange = wx.Colour(255, 180, 0); cyan = wx.Colour(0, 200, 255)
            path = gc.CreatePath(); path.MoveToPoint(30, 40); path.AddLineToPoint(100, 40); path.AddLineToPoint(140, 80)
            pen = wx.Pen(orange, 14); pen.SetCap(wx.CAP_ROUND); gc.SetPen(pen); gc.StrokePath(path)
            gc.SetBrush(wx.Brush(orange)); gc.SetPen(wx.Pen(orange, 1)); gc.DrawEllipse(80, 80, 24, 24)
            gc.SetBrush(wx.Brush(wx.Colour(50, 50, 50))); gc.DrawEllipse(87, 87, 10, 10)
            dc.SetPen(wx.Pen(cyan, 1)); dc.SetTextForeground(cyan)
            dc.DrawLine(20, 47, 20, 80); dc.DrawLine(17, 47, 23, 47); dc.DrawLine(17, 80, 23, 80)
            font = dc.GetFont(); font.SetPointSize(8); dc.SetFont(font)
            dc.DrawText("Minimum Clearance", 40, 15); dc.DrawText("Different Nets Only", 40, 2)

# --- RULE PANEL ---
class PanelClearanceRule(wx.Panel):
    def __init__(self, parent, board, rule_name="Clearance_RULE1"):
        wx.Panel.__init__(self, parent)
        self.board = board
        self.col_labels = ["Track", "SMD Pad", "TH Pad", "Via", "Poly"]
        self.row_labels = ["Track", "SMD Pad", "TH Pad", "Via", "Poly", "Hole"]
        self.saved_selection = None
        
        main_sizer = wx.BoxSizer(wx.VERTICAL)
        top_sizer = wx.BoxSizer(wx.HORIZONTAL)
        top_sizer.Add(wx.StaticText(self, label="Name"), 0, wx.ALIGN_CENTER_VERTICAL|wx.RIGHT, 5)
        self.txt_name = wx.TextCtrl(self, value=rule_name, size=(200, -1)); top_sizer.Add(self.txt_name, 0, wx.RIGHT, 15)
        top_sizer.Add(wx.StaticText(self, label="Comment"), 0, wx.ALIGN_CENTER_VERTICAL|wx.RIGHT, 5)
        self.txt_comment = wx.TextCtrl(self, size=(150, -1)); top_sizer.Add(self.txt_comment, 1, wx.RIGHT, 15)
        self.txt_id = wx.TextCtrl(self, value=''.join(random.choices(string.ascii_uppercase + string.digits, k=8)), size=(80, -1), style=wx.TE_READONLY)
        top_sizer.Add(self.txt_id, 0); main_sizer.Add(top_sizer, 0, wx.EXPAND|wx.ALL, 10)
        
        # Seçiciler
        main_sizer.Add(SectionHeader(self, "First Object (Row)"), 0, wx.EXPAND|wx.LEFT|wx.RIGHT, 10)
        r1 = wx.BoxSizer(wx.HORIZONTAL)
        self.cb_type1 = wx.ComboBox(self, value="All", choices=["All", "Net Class", "Net"], style=wx.CB_READONLY, size=(100, -1)); r1.Add(self.cb_type1, 0, wx.RIGHT, 10)
        self.cb_val1 = wx.ComboBox(self, value="", style=wx.CB_DROPDOWN); self.cb_val1.Disable(); r1.Add(self.cb_val1, 1, wx.EXPAND)
        main_sizer.Add(r1, 0, wx.EXPAND|wx.ALL, 10)

        main_sizer.Add(SectionHeader(self, "Second Object (Col)"), 0, wx.EXPAND|wx.LEFT|wx.RIGHT, 10)
        r2 = wx.BoxSizer(wx.HORIZONTAL)
        self.cb_type2 = wx.ComboBox(self, value="All", choices=["All", "Net Class", "Net"], style=wx.CB_READONLY, size=(100, -1)); r2.Add(self.cb_type2, 0, wx.RIGHT, 10)
        self.cb_val2 = wx.ComboBox(self, value="", style=wx.CB_DROPDOWN); self.cb_val2.Disable(); r2.Add(self.cb_val2, 1, wx.EXPAND)
        main_sizer.Add(r2, 0, wx.EXPAND|wx.ALL, 10)
        
        self.cb_type1.Bind(wx.EVT_COMBOBOX, lambda e: self.on_type_change(e, self.cb_type1, self.cb_val1))
        self.cb_type2.Bind(wx.EVT_COMBOBOX, lambda e: self.on_type_change(e, self.cb_type2, self.cb_val2))

        # Grid
        main_sizer.Add(SectionHeader(self, "Constraints Matrix (mm)"), 0, wx.EXPAND|wx.LEFT|wx.RIGHT, 10)
        self.grid = wx.grid.Grid(self); self.grid.CreateGrid(len(self.row_labels), len(self.col_labels))
        self.grid.SetLabelBackgroundColour(wx.Colour(240, 240, 240))
        for i, l in enumerate(self.col_labels): self.grid.SetColLabelValue(i, l); self.grid.SetColSize(i, 80)
        for i, l in enumerate(self.row_labels): self.grid.SetRowLabelValue(i, l)
        for r in range(len(self.row_labels)):
            for c in range(len(self.col_labels)):
                if c > r: self.grid.SetReadOnly(r, c, True); self.grid.SetCellBackgroundColour(r, c, wx.Colour(230, 230, 230))
                else: self.grid.SetCellValue(r, c, "0.254"); self.grid.SetCellAlignment(r, c, wx.ALIGN_LEFT, wx.ALIGN_CENTER)
        self.grid.SetRowLabelSize(70); self.grid.DisableDragGridSize(); self.grid.EnableEditing(True)
        self.grid.Bind(wx.EVT_KEY_DOWN, self.on_grid_key)
        self.grid.Bind(wx.grid.EVT_GRID_EDITOR_SHOWN, self.on_editor_shown)
        self.grid.Bind(wx.grid.EVT_GRID_CELL_CHANGED, self.on_cell_change)
        main_sizer.Add(self.grid, 1, wx.EXPAND|wx.ALL, 10); self.SetSizer(main_sizer)

    def on_grid_key(self, e): 
        if e.ControlDown() and e.GetKeyCode()==ord('A'): self.grid.SelectAll()
        else: e.Skip()
    def on_editor_shown(self, e): self.saved_selection = {'tl': self.grid.GetSelectionBlockTopLeft(), 'br': self.grid.GetSelectionBlockBottomRight(), 'rows': self.grid.GetSelectedRows(), 'cols': self.grid.GetSelectedCols()}; e.Skip()
    def on_cell_change(self, e):
        v = self.grid.GetCellValue(e.GetRow(), e.GetCol())
        if self.saved_selection:
            if self.saved_selection['tl']: 
                for i in range(len(self.saved_selection['tl'])): 
                    r1,c1=self.saved_selection['tl'][i]; r2,c2=self.saved_selection['br'][i]
                    for r in range(r1, r2+1): 
                        for c in range(c1, c2+1): 
                            if not self.grid.IsReadOnly(r,c): self.grid.SetCellValue(r,c,v)
            self.grid.ForceRefresh(); self.saved_selection=None
    
    def on_type_change(self, e, c_type, c_val):
        sel=c_type.GetValue(); c_val.Clear(); c_val.SetValue("")
        if sel=="All": c_val.Disable()
        elif sel=="Net Class":
            c_val.Enable()
            try: cls=self.board.GetAllNetClasses().keys()
            except: cls=self.board.GetDesignSettings().GetNetClasses().keys()
            lst=sorted([str(c) for c in cls]); c_val.AppendItems(lst); c_val.AutoComplete(lst)
        elif sel=="Net":
            c_val.Enable()
            lst=sorted([n.GetNetname() or "<NO NET>" for n in self.board.GetNetsByName().values()], key=str.lower)
            c_val.AppendItems(lst); c_val.AutoComplete(lst)

    def get_data(self):
        m = [self.grid.GetCellValue(r,c) for r in range(6) for c in range(5)]
        return {"name":self.txt_name.GetValue(), "comment":self.txt_comment.GetValue(), "id":self.txt_id.GetValue(), "t1":self.cb_type1.GetValue(), "v1":self.cb_val1.GetValue(), "t2":self.cb_type2.GetValue(), "v2":self.cb_val2.GetValue(), "mat":m}
    def set_data(self, d):
        self.txt_name.SetValue(d.get("name","")); self.txt_comment.SetValue(d.get("comment","")); self.txt_id.SetValue(d.get("id",""))
        self.cb_type1.SetValue(d.get("t1","All")); self.on_type_change(None,self.cb_type1,self.cb_val1); self.cb_val1.SetValue(d.get("v1",""))
        self.cb_type2.SetValue(d.get("t2","All")); self.on_type_change(None,self.cb_type2,self.cb_val2); self.cb_val2.SetValue(d.get("v2",""))
        m=d.get("mat",[]); i=0
        for r in range(6): 
            for c in range(5): 
                if i<len(m): self.grid.SetCellValue(r,c,m[i]); i+=1

    def get_limit(self, t1, t2):
        if t1 not in self.row_labels or t2 not in self.col_labels: return None
        r, c = self.row_labels.index(t1), self.col_labels.index(t2)
        if c > r: r, c = c, r 
        if c >= len(self.col_labels): return None 
        try: return float(self.grid.GetCellValue(r, c))
        except: return 0.0

# --- PANEL RULES EDITOR ---
class PanelRulesEditor(wx.Panel):
    def __init__(self, parent, board):
        wx.Panel.__init__(self, parent)
        self.board = board; self.rule_panels = {}; self.rule_counter = 1
        splitter = wx.SplitterWindow(self, style=wx.SP_LIVE_UPDATE|wx.SP_3D)
        
        self.left = wx.Panel(splitter); self.tree = wx.TreeCtrl(self.left, style=wx.TR_DEFAULT_STYLE|wx.TR_HIDE_ROOT|wx.TR_SINGLE)
        isz = (16, 16); il = wx.ImageList(isz[0], isz[1])
        self.idx_fld = il.Add(wx.ArtProvider.GetBitmap(wx.ART_FOLDER, wx.ART_OTHER, isz))
        self.idx_fil = il.Add(wx.ArtProvider.GetBitmap(wx.ART_NORMAL_FILE, wx.ART_OTHER, isz))
        self.tree.AssignImageList(il); self.init_tree()
        self.tree.Bind(wx.EVT_TREE_SEL_CHANGED, self.on_sel); self.tree.Bind(wx.EVT_TREE_ITEM_RIGHT_CLICK, self.on_rclick)
        ls = wx.BoxSizer(wx.VERTICAL); ls.Add(self.tree, 1, wx.EXPAND); self.left.SetSizer(ls)
        
        self.right = wx.Panel(splitter); rs = wx.BoxSizer(wx.VERTICAL); self.right.SetSizer(rs)
        self.cur_pnl = wx.Panel(self.right); rs.Add(self.cur_pnl, 1, wx.EXPAND)
        splitter.SplitVertically(self.left, self.right, 280); splitter.SetMinimumPaneSize(100)
        
        ms = wx.BoxSizer(wx.VERTICAL); ms.Add(splitter, 1, wx.EXPAND|wx.ALL, 5)
        bs = wx.BoxSizer(wx.HORIZONTAL)
        b_save = wx.Button(self, label="Save Project Rules"); b_save.Bind(wx.EVT_BUTTON, self.on_save_proj)
        bs.AddStretchSpacer(); bs.Add(b_save, 0, wx.ALL, 5); ms.Add(bs, 0, wx.EXPAND|wx.ALL, 5); self.SetSizer(ms)
        self.load_auto()

    def init_tree(self):
        root = self.tree.AddRoot("Root"); drc = self.tree.AppendItem(root, "Design Rules", self.idx_fld)
        elec = self.tree.AppendItem(drc, "Electrical", self.idx_fld)
        self.node_clr = self.tree.AppendItem(elec, "Clearance", self.idx_fld) 
        for i in ["Short-Circuit", "Un-Routed Net", "Un-Connected Pin", "Modified Polygon", "Creepage Distance"]: self.tree.AppendItem(elec, i, self.idx_fld)
        route = self.tree.AppendItem(drc, "Routing", self.idx_fld)
        for i in ["Width", "Routing Neck-Down", "Routing Topology", "Routing Priority", "Routing Layers", "Routing Corners", "Routing Via Style", "Fanout Control", "Wire Bonding", "Differential Pairs Routing"]: self.tree.AppendItem(route, i, self.idx_fld)
        self.tree.ExpandAll()

    def on_rclick(self, e):
        item = e.GetItem(); self.tree.SelectItem(item)
        if item == self.node_clr:
            m = wx.Menu()
            self.Bind(wx.EVT_MENU, lambda evt: self.add_rule(f"Clearance_RULE{self.rule_counter}"), m.Append(wx.ID_ANY, "Add New Rule"))
            self.Bind(wx.EVT_MENU, self.on_context_import, m.Append(wx.ID_ANY, "Import Rules (.csv)"))
            self.Bind(wx.EVT_MENU, self.on_context_export, m.Append(wx.ID_ANY, "Export Rules (.csv)"))
            self.PopupMenu(m); m.Destroy()
        elif self.tree.GetItemParent(item) == self.node_clr:
            m = wx.Menu(); self.Bind(wx.EVT_MENU, lambda evt: self.delete_rule(item), m.Append(wx.ID_ANY, "Delete Rule"))
            self.PopupMenu(m); m.Destroy()

    def add_rule(self, name, data=None):
        item = self.tree.AppendItem(self.node_clr, name, self.idx_fil)
        p = PanelClearanceRule(self.right, self.board, rule_name=name)
        if data: p.set_data(data)
        p.Hide(); self.rule_panels[item] = p; self.tree.Expand(self.node_clr); self.tree.SelectItem(item); self.rule_counter += 1

    def delete_rule(self, item):
        if wx.MessageBox("Delete?", "Confirm", wx.YES_NO|wx.ICON_WARNING)!=wx.YES: return
        if item in self.rule_panels:
            pnl = self.rule_panels[item]
            if pnl.IsShown(): self.right.GetSizer().Detach(0); pnl.Hide(); self.cur_pnl = wx.Panel(self.right); self.right.GetSizer().Add(self.cur_pnl, 1, wx.EXPAND); self.right.Layout()
            pnl.Destroy(); del self.rule_panels[item]
        self.tree.Delete(item)

    def on_context_export(self, event):
        child, cookie = self.tree.GetFirstChild(self.node_clr); r_list = []
        while child.IsOk():
            if child in self.rule_panels: r_list.append(self.rule_panels[child].get_data())
            child, cookie = self.tree.GetNextChild(self.node_clr, cookie)
        if not r_list: return
        with wx.FileDialog(self, "Save CSV", wildcard="CSV|*.csv", style=wx.FD_SAVE|wx.FD_OVERWRITE_PROMPT) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                with open(dlg.GetPath(), 'w', newline='') as f:
                    w = csv.writer(f); w.writerow(["Name","Comment","ID","Type1","Val1","Type2","Val2","Ignore","Matrix"])
                    for d in r_list: w.writerow([d["name"],d["comment"],d["id"],d["t1"],d["v1"],d["t2"],d["v2"],d["ignore"]]+d["mat"])
                wx.MessageBox("Exported.")

    def on_context_import(self, event):
        with wx.FileDialog(self, "Open CSV", wildcard="CSV|*.csv", style=wx.FD_OPEN) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                with open(dlg.GetPath(), 'r', newline='') as f:
                    r=csv.reader(f); next(r)
                    for row in r: self.add_rule(row[0], {"name":row[0],"comment":row[1],"id":row[2],"t1":row[3],"v1":row[4],"t2":row[5],"v2":row[6],"ignore":row[7],"mat":row[8:]})
                wx.MessageBox("Imported.")

    def on_sel(self, e):
        self.right.GetSizer().Detach(0); self.cur_pnl.Hide()
        self.cur_pnl = self.rule_panels.get(e.GetItem(), wx.Panel(self.right))
        self.cur_pnl.Show(); self.right.GetSizer().Add(self.cur_pnl, 1, wx.EXPAND); self.right.Layout()

    def on_save_proj(self, e):
        # TREE UPDATE FIX
        for item, panel in self.rule_panels.items(): self.tree.SetItemText(item, panel.get_data().get("name", "Rule"))
        
        path = os.path.splitext(self.board.GetFileName())[0]+"_rules_plugin.json" if self.board.GetFileName() else None
        if path: 
            with open(path, 'w') as f: json.dump([x.get_data() for x in self.rule_panels.values()], f, indent=4)
            wx.MessageBox("Saved & Tree Updated.")
    
    def load_auto(self):
        path = os.path.splitext(self.board.GetFileName())[0]+"_rules_plugin.json" if self.board.GetFileName() else None
        if path and os.path.exists(path):
            with open(path, 'r') as f: [self.add_rule(d.get("name"), d) for d in json.load(f)]

# --- PANEL DRC REPORT (DÜZELTİLMİŞ) ---
class PanelDRCReport(wx.Panel):
    def __init__(self, parent, board, rules_editor):
        wx.Panel.__init__(self, parent)
        self.board = board; self.rules_editor = rules_editor
        sizer = wx.BoxSizer(wx.VERTICAL)
        top_box = wx.BoxSizer(wx.HORIZONTAL)
        self.btn_run = wx.Button(self, label="RUN CUSTOM DRC")
        self.btn_run.SetFont(wx.Font(11, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD)); self.btn_run.SetForegroundColour(wx.RED)
        self.btn_run.Bind(wx.EVT_BUTTON, self.on_run)
        self.lbl_status = wx.StaticText(self, label="Ready")
        top_box.Add(self.btn_run, 0, wx.ALL, 10); top_box.Add(self.lbl_status, 0, wx.ALIGN_CENTER_VERTICAL|wx.ALL, 10)
        sizer.Add(top_box, 0, wx.EXPAND)
        self.lst = wx.ListCtrl(self, style=wx.LC_REPORT|wx.BORDER_SUNKEN)
        for i, t in enumerate(["Rule Name", "Violation", "Obj 1", "Obj 2", "Actual", "Limit"]): self.lst.InsertColumn(i, t, width=150)
        self.lst.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self.on_item_dbl_click)
        sizer.Add(self.lst, 1, wx.EXPAND|wx.ALL, 5); self.SetSizer(sizer)
        self.violations = []

    def on_run(self, event):
        self.lst.DeleteAllItems(); self.violations = []; self.lbl_status.SetLabel("Analysis Started...")
        wx.Yield(); panels = self.rules_editor.rule_panels.values(); total_violations = 0
        
        print(f"DEBUG: Starting DRC with {len(panels)} rules.")
        
        for rule in panels:
            data = rule.get_data(); name = data['name']
            
            # 1. DOĞRU OBJE TOPLAMA (NET CLASS FIX)
            items1 = self.collect_items(data['t1'], data['v1'])
            items2 = self.collect_items(data['t2'], data['v2'])
            
            print(f"DEBUG: Rule '{name}' -> Group1: {len(items1)} items, Group2: {len(items2)} items")
            
            for i1 in items1:
                for i2 in items2:
                    if i1 == i2: continue 
                    t1, w1, p1, n1 = get_item_info(i1); t2, w2, p2, n2 = get_item_info(i2)
                    
                    if n1 == n2: continue # Aynı net ise atla (kısa devre değil)
                    
                    limit = rule.get_limit(t1, t2)
                    if limit is None or limit == 0: continue
                    
                    # 2. HASSAS MESAFE HESABI
                    failed, gap = check_collision(i1, i2, limit)
                    
                    if failed:
                        idx = self.lst.InsertItem(self.lst.GetItemCount(), name)
                        self.lst.SetItem(idx, 1, f"{t1} vs {t2}")
                        self.lst.SetItem(idx, 2, f"{n1} ({t1})")
                        self.lst.SetItem(idx, 3, f"{n2} ({t2})")
                        self.lst.SetItem(idx, 4, f"{gap:.4f}")
                        self.lst.SetItem(idx, 5, f"{limit}")
                        self.violations.append((i1, i2)); total_violations += 1
                        
        self.lbl_status.SetLabel(f"Done. Found {total_violations} violations.")

    def collect_items(self, t, v):
        res = []
        # Tüm olası elemanları topla (Tracks + Pads + Zones)
        cands = list(self.board.GetTracks()) + [p for f in self.board.GetFootprints() for p in f.Pads()]
        # Zone eklemek için: + list(self.board.Zones()) 
        
        for x in cands:
            net = x.GetNet()
            if not net: continue
            
            # Filtreleme Mantığı
            match = False
            if t == "All": match = True
            elif t == "Net Class":
                # KiCad 8/9 API farkı gözetmeksizin netclass ismi al
                nc = net.GetNetClassName()
                if nc == v: match = True
            elif t == "Net":
                if net.GetNetname() == v: match = True
                
            if match: res.append(x)
        return res

    def on_item_dbl_click(self, event):
        idx = event.GetIndex()
        if idx < len(self.violations):
            i1, i2 = self.violations[idx]; bb = i1.GetBoundingBox(); bb.Merge(i2.GetBoundingBox())
            try: pcbnew.WindowZoom(bb.GetX(), bb.GetY(), bb.GetWidth(), bb.GetHeight())
            except: pass
            pcbnew.Refresh(); 
            for t in self.board.GetTracks(): t.ClearSelected()
            for f in self.board.GetFootprints(): 
                for p in f.Pads(): p.ClearSelected()
            i1.SetSelected(); i2.SetSelected(); pcbnew.Refresh()

# --- ANA PENCERE ---
class RulesDialogV29(wx.Dialog):
    def __init__(self, parent):
        wx.Dialog.__init__(self, parent, title="PCB Master V29 (Real DRC Engine)", style=wx.DEFAULT_DIALOG_STYLE|wx.RESIZE_BORDER|wx.STAY_ON_TOP, size=(1150, 850))
        self.board = pcbnew.GetBoard(); sizer = wx.BoxSizer(wx.VERTICAL); self.notebook = wx.Notebook(self)
        self.tab_rules = PanelRulesEditor(self.notebook, self.board); self.notebook.AddPage(self.tab_rules, "Rules Editor")
        self.tab_drc = PanelDRCReport(self.notebook, self.board, self.tab_rules); self.notebook.AddPage(self.tab_drc, "DRC Check")
        sizer.Add(self.notebook, 1, wx.EXPAND|wx.ALL, 5)
        btn_close = wx.Button(self, label="Close"); btn_close.Bind(wx.EVT_BUTTON, self.on_close); sizer.Add(btn_close, 0, wx.ALIGN_RIGHT|wx.ALL, 10)
        self.SetSizer(sizer); self.Layout(); self.Centre()
    def on_close(self, e): self.Destroy()

class NetPluginV29(pcbnew.ActionPlugin):
    def defaults(self): self.name = "PCB Master V29 (Real DRC)"; self.category = "Analiz"; self.description = "Gerçek geometrik DRC motoru."; self.show_toolbar_button = True
    def Run(self): global _main_dialog; _main_dialog = RulesDialogV29(None); _main_dialog.Show()

NetPluginV29().register()