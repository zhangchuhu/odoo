"""Validate measurements from one reference chart and render its complete columns."""
from io import BytesIO
from pathlib import Path
import re

FIELDS = {
    'vest_chest': 'Pecho del chaleco',
    'vest_length': 'Largo del chaleco',
    'trouser_waist': 'Cintura del pantalón',
    'trouser_length': 'Largo del pantalón',
    'hip': 'Cadera',
    'bust': 'Busto',
    'chest': 'Pecho',
    'waist': 'Cintura',
    'skirt_length': 'Largo de la falda',
    'dress_length': 'Largo del vestido',
    'length': 'Largo',
    'shoulder': 'Hombros',
    'sleeve_length': 'Largo de manga',
    'inseam': 'Entrepierna',
    'underbust': 'Bajo busto',
    'thigh': 'Muslo',
}
CHART_HEADING = re.compile(
    r'(?:(?:gu[ií]a|tabla|carta|cuadro)\s+de\s+(?:tallas|tamaños))|\bsize\s+(?:chart|guide)\b|尺码[表指南]',
    re.IGNORECASE,
)


def is_size_chart(text):
    return any(isinstance(line, str) and CHART_HEADING.search(line) for line in text)


def chart_source_ids(plan, refs):
    # Mixed selections also contain company gallery copies. Only an original
    # from this snapshot can supply measurements, even for a deduplicated alias.
    if plan.get('selection_version') != 2:
        return list(refs)
    snapshot = plan['snapshot_id']
    originals = {row['artifact_id'] for row in plan['source_manifest']
                 if any(origin.get('snapshot_id') == snapshot for origin in row.get('origins', ()))}
    return [ref for ref in refs if ref in originals]


def verify_draft(draft, refs):
    if not isinstance(draft, dict) or set(draft) != {'issue', 'values'}:
        raise ValueError('尺码表识别结果无效')
    issue, values = draft['issue'], draft['values']
    if issue not in (None, 'reference_missing', 'reference_conflict', 'size_labels_unclear', 'no_complete_columns'):
        raise ValueError('尺码表诊断无效')
    if issue is not None:
        if values is not None:
            raise ValueError('未核实的尺码表不能附带候选数据')
        return
    verify_input(values, refs)
    verify_columns(values['sizes'], values['measurements'])


def verify_input(values, refs):
    if (not isinstance(values, dict) or set(values) != {'reference_id', 'model_id', 'sizes', 'measurements', 'unit'}
            or not isinstance(values['reference_id'], str) or values['reference_id'] not in refs
            or (values['model_id'] is not None and values['model_id'] not in refs)
            or values['reference_id'] == values['model_id']):
        raise ValueError('请选择本任务的原商品尺码图，模特图可留空且不能与尺码图相同')
    if values['unit'] not in (None, 'cm', 'in'):
        raise ValueError('尺码单位无法核验')


def verify_columns(sizes, measurements):
    if (not isinstance(sizes, list) or not 1 <= len(sizes) <= 12
            or any(not isinstance(size, str) or not re.fullmatch(r'[A-Za-z0-9/-]{1,12}(?: ?\([A-Za-z0-9/-]{1,8}\))?', size) for size in sizes)
            or len({s.upper().replace(' ', '') for s in sizes}) != len(sizes)):
        raise ValueError('尺码标签缺失、无法辨认或重复')
    if not isinstance(measurements, dict) or measurements.keys() - FIELDS.keys():
        raise ValueError('测量字段不受支持')
    columns = {}
    removed = {key: {'column': 'missing'} for key in FIELDS if key not in measurements}
    for key, values in measurements.items():
        if not isinstance(values, list) or len(values) != len(sizes):
            raise ValueError('测量列与尺码行数不一致')
        issues = {}
        for size, value in zip(sizes, values):
            if value is None or value == 'unreadable':
                issues[size] = 'missing' if value is None else 'unreadable'
            elif (not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,3}(?:[.,][0-9]{1,2})?', value)
                  or float(value.replace(',', '.')) <= 0):
                raise ValueError('测量值无法核验')
        if issues:
            removed[key] = issues
        else:
            columns[key] = values.copy()
    if not columns:
        raise ValueError('没有完整可核验的测量列')
    return {'sizes': sizes.copy(), 'columns': columns, 'removed': removed}


def render_chart(data, model_image=None, *, unit=None, font_path=None):
    from PIL import Image, ImageDraw, ImageFont, ImageOps

    if unit not in (None, 'cm', 'in'):
        raise ValueError('尺码单位无法核验')
    font_path = font_path or Path(__file__).resolve().parents[5] / 'addons/web/static/fonts/lato/Lato-Reg-webfont.ttf'
    def font_at(size):
        return ImageFont.truetype(str(font_path), size)

    canvas = Image.new('RGB', (1200, 1200), '#f3f7fc')
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle((48, 48, 1152, 1152), radius=36, fill='white', outline='#d6e4f4', width=3)
    draw.text((88, 126), 'Guía de tallas', font=font_at(72), fill='#193659')
    subtitle = f'Medidas de la prenda ({unit})' if unit else 'Medidas de la prenda'
    draw.text((92, 227), subtitle,
              font=font_at(32), fill='#35587a')
    if model_image is not None:
        model = ImageOps.contain(ImageOps.exif_transpose(model_image).convert('RGB'), (192, 245))
        canvas.paste(model, (1110 - model.width, 78))
    keys = list(data['columns'])
    labels = ['Talla'] + [FIELDS[key] for key in keys]
    left, right, top = 83, 1117, 354
    width = (right-left)/len(labels)
    height = min(104, 700//(len(data['sizes'])+1))
    for row, size in enumerate(['']+data['sizes']):
        y = top + height * row
        draw.rectangle((left, y, right, y+height), fill=('#3566a5' if row == 0 else '#eaf2fb' if row%2 else '#f6f9fd'))
        cells = labels if row == 0 else [size] + [data['columns'][key][row-1] for key in keys]
        for col, cell in enumerate(cells):
            font_size = 28 if row == 0 else min(38, height-12)
            font = font_at(font_size)
            while draw.textlength(cell, font=font) > width-14:
                font_size -= 1
                font = font_at(font_size)
            draw.text((left+width*(col+.5), y+height/2), cell, font=font, anchor='mm',
                      fill='white' if row == 0 else '#193659')
    output = BytesIO()
    canvas.save(output, 'PNG')
    return output.getvalue()
