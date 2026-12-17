# -*- coding: utf-8 -*-
"""在 UE 5.8 编辑器 Python 中调用 hook_monster()。导入本模块不修改资产。"""
import json
import unreal
from editor_toolset.toolsets.blueprint import BlueprintTools as hk_tools


hk_bp_path = '/Game/Monster/BP_Monster'
hk_bt_path = '/Game/Monster/AI/BT_Monster'
hk_tag = 'MonsterAI.BehaviorTreeHook.v1'
# C++ UFunction 全路径和引脚的原始 FName 均不受编辑器显示语言影响。
hk_functions = {
    'spawn': '/Script/Engine.Pawn.SpawnDefaultController',
    'ctrl': '/Script/Engine.Pawn.GetController',
    'ai': '/Script/AIModule.AIBlueprintHelperLibrary.GetAIController',
    'valid': '/Script/Engine.KismetSystemLibrary.IsValid',
    'run': '/Script/AIModule.AIController.RunBehaviorTree',
    'consume': '/Script/Engine.Pawn.ConsumeMovementInputVector',
    'stop': '/Script/Engine.MovementComponent.StopMovementImmediately',
    'disable': '/Script/Engine.CharacterMovementComponent.DisableMovement',
    'walk': '/Script/Engine.CharacterMovementComponent.SetMovementMode',
}
hk_links = (
    ('begin', 'then', 'spawn', 'execute'), ('spawn', 'then', 'guard', 'execute'),
    ('ctrl', 'ReturnValue', 'ai', 'ControlledActor'), ('ai', 'ReturnValue', 'valid', 'Object'),
    ('valid', 'ReturnValue', 'guard', 'Condition'), ('guard', 'then', 'run', 'execute'),
    ('ai', 'ReturnValue', 'run', 'self'), ('on', 'then', 'stop', 'execute'),
    ('movement', 'CharacterMovement', 'stop', 'self'), ('stop', 'then', 'consume', 'execute'),
    ('consume', 'then', 'disable', 'execute'), ('movement', 'CharacterMovement', 'disable', 'self'),
    ('disable', 'then', 'delay', 'execute'), ('delay', 'then', 'off', 'execute'),
    ('off', 'then', 'walk', 'execute'), ('movement', 'CharacterMovement', 'walk', 'self'),
)


def hk_require(ok, why):
    if not ok:
        raise RuntimeError('BP_Monster AI: ' + why)


def hk_info(node):
    return hk_tools.get_node_infos([node])[0]


def hk_pin(node, name, output=False):
    info = hk_info(node)
    pins = list(info.output_pins if output else info.input_pins)
    matches = [p for p in pins if str(p.name).casefold() == name.casefold()]
    hk_require(len(matches) == 1,
               f'{node.get_name()} 找不到唯一引脚 {name}，现有：{[str(p.name) for p in pins]}')
    return matches[0]


def hk_dst(node, name='then'):
    return [p.node for p in hk_pin(node, name, True).connected_pins]


def hk_pkey(pin_id):
    return (pin_id.node.get_name(), str(pin_id.direction), pin_id.index_id)


def hk_wire(roles, edge, check=False):
    a, out_name, b, in_name = edge
    out = hk_pin(roles[a], out_name, True)
    inp = hk_pin(roles[b], in_name)
    if not check:
        hk_tools.connect_pins(out.pin_id, inp.pin_id)
    else:
        hk_require(hk_pkey(out.pin_id) in {hk_pkey(p) for p in inp.connected_pins},
                   f'缺少连线 {a}.{out_name} -> {b}.{in_name}')


def hk_legacy(infos, begin, tick):
    """只移除两条旧执行链及其独占的纯输入节点，不删除被其他事件使用的节点。"""
    data = {n.node.get_name(): n for n in infos}
    exe = str(hk_pin(begin, 'then', True).type_id)
    names = {begin.get_name(), tick.get_name()}
    def reach(seeds):
        seen, todo = set(), list(seeds)
        while todo:
            x = todo.pop()
            if x not in seen:
                seen.add(x)
                todo.extend(p.node.get_name() for pin in data[x].output_pins
                            if str(pin.type_id) == exe for p in pin.connected_pins)
        return seen
    legacy = reach(names)
    other_roots = {x for x,n in data.items() if x not in names and
                   any(str(p.type_id) == exe for p in n.output_pins) and
                   not any(str(p.type_id) == exe for p in n.input_pins)}
    hk_require(not (legacy & reach(other_roots)), '旧巡逻和其他事件共用执行链，未修改')
    # 验证不是意外改写了 BeginPlay：必须有 GetAllActorsOfClass 及 PatrolPath 写点。
    from_begin = reach([begin.get_name()])
    sigs = [{str(p.name).lower() for p in [*data[x].input_pins, *data[x].output_pins]}
            for x in from_begin]
    hk_require(any({'actorclass', 'outactors'} <= s for s in sigs) and
               any('patrolpath' in s and 'execute' in s for s in sigs),
               'BeginPlay 不再是已知的场景巡逻路径回退，未修改')
    hk_require(len(reach([tick.get_name()])) > 1, '旧 Tick 没有执行链，未修改')
    pure = set()
    todo = list(legacy)
    while todo:
        x = todo.pop()
        for pin in data[x].input_pins:
            if str(pin.type_id) == exe:
                continue
            for link in pin.connected_pins:
                y = link.node.get_name()
                ni = data[y]
                if y not in pure | legacy and not any(str(p.type_id) == exe for p in
                                                      [*ni.input_pins, *ni.output_pins]):
                    pure.add(y)
                    todo.append(y)
    while True:
        shared = {x for x in pure if any(k.node.get_name() not in (legacy | pure)
                  for p in data[x].output_pins for k in p.connected_pins)}
        if not shared:
            break
        pure -= shared
    keep = legacy | pure
    for x in legacy:
        hk_require(all(k.node.get_name() in keep for p in data[x].output_pins
                       for k in p.connected_pins), '旧执行节点的输出仍被其他逻辑使用：' + x)
    return [data[x].node for x in sorted(keep - {begin.get_name()})]


def hk_begin_reaches_spawn(roles):
    """BeginPlay 可直接接 SpawnDefaultController，也可先经过运行时修复节点。"""
    then_out = hk_pin(roles['begin'], 'then', True)
    spawn_key = hk_pkey(hk_pin(roles['spawn'], 'execute').pin_id)
    seen = set()
    todo = [(hk_pkey(p), p.node) for p in then_out.connected_pins]
    while todo:
        key, node = todo.pop()
        if key == spawn_key:
            return True
        name = node.get_name()
        hk_require(name not in seen and len(seen) < 8,
                   '缺少连线 begin.then -> spawn.execute')
        seen.add(name)
        hk_require(key == hk_pkey(hk_pin(node, 'execute').pin_id),
                   '缺少连线 begin.then -> spawn.execute')
        nxt = hk_pin(node, 'then', True).connected_pins
        hk_require(len(nxt) <= 1, 'BeginPlay 的修复节点 then 存在多个分支')
        todo.extend((hk_pkey(p), p.node) for p in nxt)
    raise RuntimeError('BP_Monster AI: 缺少连线 begin.then -> spawn.execute')


def hk_validate(roles, bt, ed):
    for edge in hk_links:
        if edge == ('begin', 'then', 'spawn', 'execute'):
            hk_begin_reaches_spawn(roles)
        else:
            hk_wire(roles, edge, check=True)
    hk_require(hk_pin(roles['run'], 'BTAsset').value == bt.get_path_name(), '行为树资产引脚不符')
    hk_require(str(hk_pin(roles['walk'], 'NewMovementMode').value) == 'MOVE_Walking', '没有恢复 Walking')
    hk_require(not ed.find_event_node('ReceiveTick'), '旧 Tick 事件仍存在')


def hook_monster():
    """预检资产和旧链 → 创建并校验新节点 → 接通旧事件 → 编译并只保存 BP_Monster。"""
    from editor_toolset.toolsets.programmatic import _TransactionScope
    lib = unreal.EditorAssetLibrary
    bp, bt = lib.load_asset(hk_bp_path), lib.load_asset(hk_bt_path)
    hk_require(isinstance(bp, unreal.Blueprint) and isinstance(bt, unreal.BehaviorTree),
               '需要现有 BP_Monster 和已生成的 BT_Monster')
    graph = hk_tools.get_graph(bp, 'EventGraph')
    ed = unreal.BlueprintGraphEditor.get_graph_editor(graph)
    old = {n.get_name(): n for n in ed.list_all_nodes()}
    tag = lib.get_metadata_tag(bp, hk_tag)
    if tag:
        mapping = json.loads(tag)
        hk_require(set(mapping.values()) <= set(old), '已有接入记录但事件图节点缺失，未修改')
        hk_validate({k: old[v] for k,v in mapping.items()}, bt, ed)
        return 'BP_Monster 已接入 BT_Monster，连线校验通过；未重复改写。'
    required = {'PatrolPath', 'bStunned', 'StunDuration'}
    hk_require(required <= {str(x) for x in hk_tools.list_variables(bp)}, '原有成员变量不完整')
    cdo = hk_tools.get_default_object(bp)
    hk_require(isinstance(cdo, unreal.Character), 'BP_Monster 不是 Character')
    controller_class = cdo.get_editor_property('ai_controller_class')
    hk_require(not controller_class or unreal.MathLibrary.class_is_child_of(
        controller_class, unreal.AIController.static_class()), '原有控制器不是 AIController，未覆盖')
    hk_require(abs(float(cdo.get_editor_property('StunDuration')) - 3.0) < 1e-5, '原有眩晕时长不是 3 秒')
    keys = {'begin': 'K2Node_Event_0', 'on': 'K2Node_VariableSet_0', 'off': 'K2Node_VariableSet_1'}
    hk_require(set(keys.values()) | {'K2Node_Event_2', 'K2Node_CustomEvent_0'} <= set(old),
               '原事件节点不匹配，未修改')
    roles = {k: old[v] for k,v in keys.items()}
    begin, tick = roles['begin'], old['K2Node_Event_2']
    on, off = roles['on'], roles['off']
    stun = old['K2Node_CustomEvent_0']
    hk_require(ed.find_event_node('ReceiveBeginPlay') == begin and ed.find_event_node('ReceiveTick') == tick,
               '原 BeginPlay/Tick 标识不匹配')
    hk_require('stun' in str(stun.get_node_title()).lower() and len(hk_dst(stun)) == 1 and
               on in hk_dst(hk_dst(stun)[0], 'else') + hk_dst(hk_dst(stun)[0], 'then'), '原 Stun 分支不匹配')
    for n, values in [(on, ('true', '1')), (off, ('false', '0', ''))]:
        p = hk_pin(n, 'bStunned')
        hk_require(not p.connected_pins and str(p.value).lower() in values, '原 bStunned 写入值不匹配')
    nxt = hk_dst(on)
    hk_require(len(nxt) == 1 and hk_dst(nxt[0]) == [off] and not hk_dst(off), '原 Stun 延时链不匹配')
    roles['delay'] = nxt[0]
    duration = hk_pin(roles['delay'], 'Duration')
    hk_require(bool(duration.connected_pins) or abs(float(duration.value) - 3.0) < 1e-5, '原延时未配置')
    remove = hk_legacy(hk_tools.get_node_infos(list(old.values())), begin, tick)
    hk_require(not set(keys.values()) & {n.get_name() for n in remove}, '旧图和保留事件重叠')
    # 先构建分离的新节点；任何类型、引脚或资产字面值异常均先于旧节点删除。
    with _TransactionScope('MonsterAI', 'Connect Monster behavior tree and stun') as tx:
        positions = {'spawn': (280,0), 'ctrl': (0,260), 'ai': (250,260), 'valid': (510,210),
                     'guard': (750,0), 'run': (1010,0), 'stop': (280,0), 'consume': (565,0),
                     'disable': (850,0), 'movement': (330,235), 'walk': (1710,0)}
        pos_b, pos_s = begin.get_node_pos(), on.get_node_pos()
        for role in [*hk_functions, 'guard', 'movement']:
            if role in hk_functions:
                owner, func = hk_functions[role].rsplit('.', 1)
                node = ed.add_call_function_node(owner + ':' + func) or ed.add_call_function_node(hk_functions[role])
            elif role == 'guard':
                node = ed.add_branch_node()
            else:
                node = ed.add_get_member_variable_node('CharacterMovement', '/Script/Engine.Character')
            hk_require(node, f'无法创建 {role}: {hk_functions.get(role, role)}')
            roles[role] = node
            base = pos_b if role in ('spawn', 'ctrl', 'ai', 'valid', 'guard', 'run') else pos_s
            dx, dy = positions[role]
            node.set_node_pos(unreal.IntPoint(base.x+dx, base.y+dy))
        hk_tools.set_pin_value(hk_pin(roles['run'], 'BTAsset').pin_id, bt.get_path_name())
        hk_tools.set_pin_value(hk_pin(roles['walk'], 'NewMovementMode').pin_id, 'MOVE_Walking')
        anchors = []
        for edge in hk_links:
            a, out_pin, b, in_pin = edge
            hk_pin(roles[a], out_pin, True)
            hk_pin(roles[b], in_pin)
            if a in ('begin', 'on', 'off') or b == 'delay':
                anchors.append(edge)
            elif a != 'delay':  # Delay -> bStunned=false 保留原线。
                hk_wire(roles, edge)
        hk_require(str(hk_pin(roles['run'], 'BTAsset').value) == bt.get_path_name() and
                   str(hk_pin(roles['walk'], 'NewMovementMode').value) == 'MOVE_Walking', '新节点字面值未被接受')
        ed.remove_nodes(remove)
        # 用原生 break_single_pin_link；PinID 是 UE struct，避免依赖不同 wrapper 的对象相等比较。
        a = hk_tools._resolve_pin(hk_pin(on, 'then', True).pin_id)
        a.break_single_pin_link(hk_tools._resolve_pin(hk_pin(roles['delay'], 'execute').pin_id))
        for edge in anchors:
            hk_wire(roles, edge)
        roles['delay'].set_node_pos(unreal.IntPoint(pos_s.x+1100, pos_s.y))
        off.set_node_pos(unreal.IntPoint(pos_s.x+1440, pos_s.y))
        hk_tools.set_variable_instance_editable(bp, 'PatrolPath', True)
        hk_validate(roles, bt, ed)
        hk_tools.compile_blueprint(bp)
        if not controller_class:
            hk_tools.get_default_object(bp).set_editor_property('ai_controller_class', unreal.AIController.static_class())
        lib.set_metadata_tag(bp, hk_tag, json.dumps({k: n.get_name() for k,n in roles.items()}))
        hk_require(lib.save_loaded_asset(bp, only_if_is_dirty=False), '蓝图编译成功但未能保存')
        tx.commit()
    return f'BP_Monster 已编译保存；接入 {bt.get_path_name()}，移除了 {len(remove)} 个旧巡逻节点。'
