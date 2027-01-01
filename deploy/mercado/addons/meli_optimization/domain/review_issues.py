"""Chinese operator summaries. Never modify the signed candidate report."""
import re


_CHECKS = {
    'garment_construction': ('服装结构', '请对照商品参考图核对领口、袖型、版型和长度。'),
    'color_material': ('颜色与材质', '请核对服装颜色、面料和纹理是否与商品一致。'),
    'garment_details': ('服装细节', '请核对图案、纽扣、口袋和其他服装细节。'),
    'identity_pose': ('人物与姿势', '请对照目标构图核对人物外观、姿势和肢体细节。'),
    'accessories': ('配饰', '请对照目标构图核对首饰、包和其他配饰。'),
    'scene_lighting_framing': ('场景、光线与构图', '请核对背景、光线、取景和裁切范围。'),
    'text_layout': ('文字与排版', '请核对文字内容、位置和画面布局。'),
    'footwear': ('鞋子', '请核对鞋款与整体搭配。'),
    'hair_makeup': ('妆发', '请核对发型和妆容。'),
    'identity_policy': ('人物外观', '请核对模特是否符合本次要求。'),
    'skin_lighting': ('肤色与光线', '请核对肤色和光线是否自然。'),
    'natural_pose': ('人物姿势', '请核对姿势和肢体比例是否自然。'),
}

_DEFECTS = {
    'wrong_collar': ('garment_construction', '领型与商品参考图不一致。'),
    'open_front': ('garment_construction', '请核对衣襟的开合方式。'),
    'missing_sleeve': ('garment_construction', '衣袖缺失。'),
    'wrong_skirt_shape': ('garment_construction', '裙型与商品参考图不一致。'),
    'wrong_length': ('garment_construction', '服装长度与商品参考图不一致。'),
    'original_clothing_remains': ('garment_construction', '仍可见目标构图中的原有服装。'),
    'wrong_color': ('color_material', '服装颜色与目标色不一致。'),
    'secondary_garment_details_changed': ('garment_details', '其他服装细节发生变化。'),
    'identity_changed': ('identity_pose', '模特外观与要求不一致。'),
    'pose_changed': ('identity_pose', '人物姿势发生变化。'),
    'anatomy_distortion': ('identity_pose', '人物肢体或比例异常。'),
    'bad_occlusion': ('identity_pose', '画面中的遮挡关系异常。'),
    'accessory_changed': ('accessories', '配饰与目标构图不一致。'),
    'background_changed': ('scene_lighting_framing', '背景与目标构图不一致。'),
    'layout_changed': ('scene_lighting_framing', '画面布局或取景发生变化。'),
    'missing_infographic_instance': ('text_layout', '图文中的展示内容有缺失。'),
    'text_changed': ('text_layout', '文字内容发生变化。'),
}


def _description(name, evidence, report, findings):
    if isinstance(evidence, str) and re.search('[一-鿿]', evidence) and not re.search('[a-zA-Z]', evidence):
        return evidence
    # Older reports have free-form English evidence. Only describe details supported by the report.
    if name == 'accessories' and isinstance(evidence, str) and re.search(
            r'\bnecklace\b[^.!?]*?\b(?:is absent|is missing|was removed)\b', evidence, re.I):
        return '候选图缺少目标构图中的项链。'
    if name == 'garment_construction' and report.get('length_status') == 'unknown':
        if isinstance(evidence, str) and re.search(r'\bskirt\b', evidence, re.I) and re.search(
                r'\b(?:beyond the lower frame|crop cuts through the skirt)\b', evidence, re.I):
            return '画面未完整显示裙摆，无法确认裙长，请对照商品参考图核对。'
        return '无法确认服装长度，请对照商品参考图核对下摆或裤脚。'
    return ''.join(findings) or _CHECKS[name][1]


def review_issues(report):
    """Combine per-image checks, comparison findings and styling into one row per issue."""
    if not report:
        return []
    issues = {}
    for check in report.get('checks', []):
        name = check.get('name')
        if name in _CHECKS and check.get('status') in ('failed', 'unknown'):
            issues[name] = dict(name=name, label=_CHECKS[name][0], status=check['status'],
                                evidence=check.get('evidence'))
    defects = {}
    for key in ('skill_report', 'comparison_report'):
        source = report.get(key)
        if not isinstance(source, dict):
            continue
        for code in [source.get('primary_defect'), *(source.get('critical_defects') or [])]:
            if isinstance(code, str) and code in _DEFECTS:
                name, message = _DEFECTS[code]
                defects[code] = (name, message)
                issues.setdefault(name, dict(name=name, label=_CHECKS[name][0]))['status'] = 'failed'
    for check in report.get('styling_checks') or []:
        name, status = check.get('name'), check.get('status')
        if status not in ('fail', 'unknown') or name not in _CHECKS or check.get('reason') in defects:
            continue
        issue = issues.setdefault(name, dict(name=name, label=_CHECKS[name][0], status='unknown'))
        if status == 'fail':
            issue['status'] = 'failed'
    for name, issue in issues.items():
        findings = [message for field, message in defects.values() if field == name]
        issue['evidence'] = _description(name, issue.get('evidence'), report, findings)
    return list(issues.values())
