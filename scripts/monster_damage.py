# -*- coding: utf-8 -*-
"""UE 5.8 editor-only authoring entry point: build_monster_damage(). No work on import.

怪物侧接触伤害：变量/CDO 默认值 -> DamageTrigger 组件与胶囊 Pawn 通道 ->
行为树任务维护 bIsChasing -> 事件图伤害链 -> 编译保存并复查。可重复执行。
"""
import json
import unreal
from editor_toolset.toolsets.blueprint import BlueprintTools as _tools
from editor_toolset.toolsets.actor import ActorTools as _actor
from editor_toolset.toolsets.object import ObjectTools as _objects

_MONSTER = '/Game/Monster/BP_Monster'
_MONSTER_C = '/Game/Monster/BP_Monster.BP_Monster_C'
_TAG = 'MonsterAI.DamageBuilder.v1'
_TRIGGER = 'DamageTrigger'
_CAPSULE = 'CollisionCylinder'
# name: (Blueprint variable type, authoritative NewVariables.DefaultValue, CDO python value)
_VARS = {
    'Damage': ('float', '1.0', 1.0),
    'DamageCooldown': ('float', '3.0', 3.0),
    'bIsChasing': ('bool', 'false', False),
    'bCanDealDamage': ('bool', 'true', True),
}
def _enum_value(enum_type, *candidates):
    for name in candidates:
        value = getattr(enum_type, name, None)
        if value is not None:
            return value
    key = candidates[0].upper()
    for name in dir(enum_type):
        if key in str(name).upper():
            return getattr(enum_type, name)
    raise RuntimeError(f'怪物伤害：在 {enum_type} 中找不到 {candidates}')


_QUERY_ONLY = _enum_value(unreal.CollisionEnabled, 'QUERY_ONLY', 'ECC_QUERY_ONLY')


def _must(value, message):
    if not value:
        raise RuntimeError('怪物伤害：' + message)
    return value


def _tasks():
    """Load monster_ai_tasks without assuming F:/MCP is on sys.path."""
    try:
        import monster_ai_tasks as module
        return module
    except ImportError:
        pass
    import runpy
    import types
    from pathlib import Path
    here = Path(globals().get('__file__') or 'F:/MCP/monster_damage.py').resolve().parent
    for candidate in (here / 'monster_ai_tasks.py', Path('F:/MCP/monster_ai_tasks.py')):
        if candidate.is_file():
            return types.SimpleNamespace(**runpy.run_path(str(candidate)))
    raise RuntimeError('怪物伤害：找不到 monster_ai_tasks.py')


class _TagAssets:
    """Make monster_ai_tasks._Graph use our own metadata tag for node ownership."""
    def __init__(self, subsystem, tag):
        self._s, self._tag = subsystem, tag

    def get_metadata_tag(self, obj, key):
        return self._s.get_metadata_tag(obj, self._tag)

    def set_metadata_tag(self, obj, key, value):
        return self._s.set_metadata_tag(obj, self._tag, value)


def _subobjects(bp):
    sds = _must(unreal.get_engine_subsystem(unreal.SubobjectDataSubsystem), '缺少 SubobjectDataSubsystem')
    lib = unreal.SubobjectDataBlueprintFunctionLibrary
    result = []
    for handle in sds.k2_gather_subobject_data_for_blueprint(bp):
        data = lib.get_data(handle)
        if lib.is_component(data):
            obj = lib.get_associated_object(data)
            result.append((obj, str(lib.get_variable_name(data)), str(obj.get_name()) if obj else ''))
    return result


def _component(bp, name):
    hits = [obj for obj, var, oname in _subobjects(bp)
            if obj and (var.casefold() == name.casefold() or oname.casefold() == name.casefold()
                        or oname.casefold().startswith(name.casefold() + '_gen_variable'))]
    _must(len(hits) <= 1, f'组件 {name} 出现多个匹配')
    return hits[0] if hits else None


def _trigger_state(comp):
    return {
        'radius': float(comp.get_editor_property('sphere_radius')),
        'profile': str(comp.get_collision_profile_name()),
        'enabled': comp.get_collision_enabled(),
        'overlaps': bool(json.loads(_objects.get_properties(
            comp, ['bGenerateOverlapEvents']))['bGenerateOverlapEvents']),
    }


def _check_trigger(bp, comp):
    _must(isinstance(comp, unreal.SphereComponent), f'{_TRIGGER} 不是 SphereComponent')
    state = _trigger_state(comp)
    _must(abs(state['radius'] - 45.0) < 1e-4, f'{_TRIGGER} 半径不符: {state}')
    _must(state['profile'].casefold() == 'OverlapAllDynamic'.casefold(), f'{_TRIGGER} 碰撞预设不符: {state}')
    _must(state['enabled'] == _QUERY_ONLY, f'{_TRIGGER} 未设为 QueryOnly: {state}')
    _must(state['overlaps'], f'{_TRIGGER} 未生成重叠事件: {state}')
    parent = _actor.get_parent_component(comp)
    _must(parent and _CAPSULE.casefold() in str(parent.get_name()).casefold(),
          f'{_TRIGGER} 的父组件是 {parent}，应为 {_CAPSULE}')
    return state


def _ensure_trigger(bp):
    comp = _component(bp, _TRIGGER)
    if comp is None:
        capsule = _must(_component(bp, _CAPSULE), f'找不到 {_CAPSULE} 组件模板')
        _must(isinstance(capsule, unreal.CapsuleComponent), f'{_CAPSULE} 不是 CapsuleComponent')
        created = _actor.add_component(capsule, unreal.SphereComponent.static_class(), _TRIGGER)
        _must(created, f'无法创建 {_TRIGGER} 组件')
        comp = _must(_component(bp, _TRIGGER), f'创建后找不到 {_TRIGGER} 组件模板')
    comp.set_sphere_radius(45.0)
    comp.set_collision_profile_name('OverlapAllDynamic')
    comp.set_collision_enabled(_QUERY_ONLY)
    _must(_objects.set_properties(comp, '{"bGenerateOverlapEvents":true}'),
          f'{_TRIGGER} 无法开启重叠事件')
    return _check_trigger(bp, comp)


def _pawn_response(entries):
    return next((e for e in entries if str(e.get('channel', '')).casefold() == 'pawn'), None)


def _ensure_capsule(bp):
    """Only the Pawn channel is touched; every other channel keeps its Pawn profile response.

    unreal.CollisionResponse is not exposed as a Python enum in UE 5.8.1, so write the
    authoritative BodyInstance.CollisionResponses.ResponseArray as nested JSON instead.
    """
    cap = _must(_component(bp, _CAPSULE), f'找不到 {_CAPSULE} 组件模板')
    _must(isinstance(cap, unreal.CapsuleComponent), f'{_CAPSULE} 不是 CapsuleComponent')
    entries = json.loads(_objects.get_properties(cap, ['bodyInstance']))['bodyInstance'][
        'collisionResponses']['responseArray']
    pawn = _pawn_response(entries)
    if pawn is None or pawn['response'] != 'ECR_Block':
        entries = [e for e in entries if str(e.get('channel', '')).casefold() != 'pawn']
        entries.append({'channel': 'Pawn', 'response': 'ECR_Block'})
        _must(_objects.set_properties(cap, json.dumps({'bodyInstance': {
            'collisionResponses': {'responseArray': entries}}})),
            f'{_CAPSULE} 的 Pawn 阻挡响应写入失败')
    entries = json.loads(_objects.get_properties(cap, ['bodyInstance']))['bodyInstance'][
        'collisionResponses']['responseArray']
    pawn = _pawn_response(entries)
    _must(pawn is not None and pawn['response'] == 'ECR_Block',
          f'{_CAPSULE} 对 Pawn 通道仍不是 Block')
    return cap


def _ensure_variables(bp):
    """Create variables with their NewVariables[].DefaultValue (compile-time authoritative)."""
    graph = _must(unreal.BlueprintEditorLibrary.find_event_graph(bp), 'BP_Monster 没有事件图')
    ed = _must(unreal.BlueprintGraphEditor.get_graph_editor(graph), '无法打开事件图编辑器')
    for name, (kind, text, _) in _VARS.items():
        if name not in {str(x) for x in _tools.list_variables(bp)}:
            pin_type = _must(unreal.BlueprintEditorLibrary.get_basic_type_by_name(
                'real' if kind == 'float' else kind), f'无法构造 {name} 的类型')
            _must(ed.add_member_variable(name, pin_type, text), f'无法新增变量 {name}')
    for name in ('Damage', 'DamageCooldown'):
        _tools.set_variable_instance_editable(bp, name, True)
    _must(set(_VARS) <= {str(x) for x in _tools.list_variables(bp)}, '新增变量未全部出现在 BP_Monster')


def _ensure_defaults(bp):
    """Repair NewVariables[].DefaultValue on re-entry; normally a no-op read check."""
    variables = list(bp.get_editor_property('new_variables'))
    by_name = {str(v.get_editor_property('var_name')): v for v in variables}
    _must(set(_VARS) <= set(by_name), 'NewVariables 中缺少新增变量')
    dirty = False
    for name, (_, text, _) in _VARS.items():
        var = by_name[name]
        if str(var.get_editor_property('default_value')) != text:
            var.set_editor_property('default_value', text)
            dirty = True
    if dirty:
        bp.set_editor_property('new_variables', variables)
        bp.modify()
    read = {str(v.get_editor_property('var_name')): str(v.get_editor_property('default_value'))
            for v in bp.get_editor_property('new_variables')}
    for name, (_, text, _) in _VARS.items():
        _must(read.get(name) == text, f'{name} 的蓝图变量默认值是 {read.get(name)!r}，应为 {text!r}')


def _defaults_ok(bp):
    cdo = _tools.get_default_object(bp)
    for name, (_, _, expected) in _VARS.items():
        try:
            actual = cdo.get_editor_property(name)
        except Exception:
            return False
        if isinstance(expected, bool):
            if bool(actual) is not expected:
                return False
        elif abs(float(actual) - expected) > 1e-5:
            return False
    return True


def _repair_cdo(bp):
    """Last resort after the final compile: write CDO, dirty the package, save (no recompile)."""
    cdo = _tools.get_default_object(bp)
    for name, (_, _, expected) in _VARS.items():
        cdo.set_editor_property(name, expected)
    bp.modify()
    _must(unreal.EditorAssetLibrary.save_loaded_asset(bp, False), 'CDO 默认值修复后保存失败')
    _must(_defaults_ok(bp), '编译/保存后 CDO 默认值仍不是 1.0/3.0/false/true')


def _compile_save(bp):
    _tools.compile_blueprint(bp)
    _must(unreal.EditorAssetLibrary.save_loaded_asset(bp, False),
          f'{bp.get_path_name()} 编译成功但保存失败')


def _ensure_graph(bp, assets):
    T = _tasks()
    must, pins, link, value, node_ref = T._must, T._pins, T._link, T._value, T._node_ref
    pin = T._pin

    class DGraph(T._Graph):
        def discover(self, key, filt, exact, xy, prefer='', **inputs):
            def create():
                ids = [i for i in _tools.find_node_types(self.graph, filt, [])
                       if i.rsplit('|', 1)[-1].casefold() == exact.casefold()]
                if prefer:
                    narrowed = [i for i in ids if prefer.casefold() in i.casefold()]
                    if narrowed:
                        ids = narrowed
                _must(len(ids) == 1, f'{filt} 的候选节点类型为 {ids}')
                return _must(self.ed.create_node_from_name(ids[0], unreal.Vector2D(0, 0), [], None),
                             f'无法创建节点 {ids[0]}')
            n = self.node(key, xy, create)
            for p, v in inputs.items():
                value(n, p, v)
            return n

        def local_call(self, key, name, xy):
            return self.node(key, xy, lambda: _must(self.ed.add_call_function_node(name),
                                                    f'无法创建自定义事件调用 {name}'))

        def custom_event(self, key, name, xy):
            return self.node(key, xy, lambda: _must(self.ed.add_custom_event_node(name),
                                                    f'无法创建自定义事件 {name}'))

        def bound_event(self, key, comp, xy):
            return self.node(key, xy,
                             lambda: _tools.add_component_bound_event(comp, 'OnComponentBeginOverlap', self.graph))

    graph = must(unreal.BlueprintEditorLibrary.find_event_graph(bp), 'BP_Monster 没有事件图')
    # BeginPlay's runtime fixes were added by hand; recycled node names can carry stale
    # metadata for older deleted nodes, which would collide with managed keys like dmg_player.
    editor = must(unreal.BlueprintGraphEditor.get_graph_editor(graph), '无法打开事件图编辑器')
    begin_play = editor.find_event_node('ReceiveBeginPlay')
    if begin_play is not None:
        chain = None
        for out_pin in begin_play.list_output_pins():
            if str(out_pin.get_pin_name()).casefold() == 'then' and out_pin.list_connected_pins():
                chain = out_pin.list_connected_pins()[0].get_owning_node()
        for _ in range(8):
            if chain is None:
                break
            assets.set_metadata_tag(chain, _TAG, '')
            for in_pin in chain.list_input_pins():
                if str(in_pin.get_pin_name()).casefold() == 'self':
                    for src in in_pin.list_connected_pins():
                        assets.set_metadata_tag(src.get_owning_node(), _TAG, '')
            nxt = None
            for out_pin in chain.list_output_pins():
                if (str(out_pin.get_pin_name()).casefold() == 'then'
                        and out_pin.list_connected_pins()):
                    nxt = out_pin.list_connected_pins()[0].get_owning_node()
                    break
            chain = nxt
    g = DGraph(bp, graph, _TagAssets(assets, _TAG), [])
    must(g.ed.find_event_node('ReceiveTick') is None, '事件图中不应存在 ReceiveTick')
    apply_ids = [i for i in _tools.find_node_types(graph, 'ApplyDamage', [])
                 if i.rsplit('|', 1)[-1].casefold() == 'applydamage']
    must(any('BPThirdPersonCharacter'.casefold() in i.casefold() for i in apply_ids),
         f'玩家蓝图尚未提供 ApplyDamage 函数：{apply_ids}')

    edges = []
    def connect(src, dst, in_pin):
        link(src, dst, in_pin)
        edges.append((src, dst, in_pin))

    def verify_edges():
        for src, dst, in_pin in edges:
            a, b = pin(src[0], src[1], True), pin(dst, in_pin)
            must(any(o.is_same_native_pin(b) for o in a.list_connected_pins()),
                 f'缺少连线 {src[0].get_name()}.{src[1]} -> {dst.get_name()}.{in_pin}')

    # ---- TryMonsterDamage: bIsChasing && !bStunned && bCanDealDamage -> ... ----
    event = g.custom_event('dmg_try_event', 'TryMonsterDamage', (0, 12))
    chasing = g.member('dmg_chase_get', 'bIsChasing', '', None, (1, 14))
    stunned = g.member('dmg_stun_get', 'bStunned', '', None, (1, 15))
    not_stunned = g.math('dmg_not_stun', 'Not_PreBool', (2, 15), A=stunned)
    chase_ok = g.math('dmg_and_chase', 'BooleanAND', (3, 14), A=chasing, B=not_stunned)
    can = g.member('dmg_can_get', 'bCanDealDamage', '', None, (2, 17))
    gate = g.math('dmg_and_can', 'BooleanAND', (4, 13), A=chase_ok, B=can)
    flow, _ = g.branch('dmg_gate_branch', gate, (event, 'then'), (5, 12))
    connect(gate, g.owned['dmg_gate_branch'], 'Condition')
    connect((event, 'then'), g.owned['dmg_gate_branch'], 'execute')

    player = node_ref(g.call('dmg_player', 'GameplayStatics.GetPlayerPawn', (5, 16), PlayerIndex='0'))
    player_valid = g.valid('dmg_player_valid', player, (6, 16))
    flow, _ = g.branch('dmg_player_branch', player_valid, flow, (7, 12))
    connect(player_valid, g.owned['dmg_player_branch'], 'Condition')

    trigger = g.member('dmg_trigger_get', _TRIGGER, '', None, (6, 18))
    overlap = g.call('dmg_is_overlapping', 'PrimitiveComponent.IsOverlappingActor', (7, 17), Other=player)
    connect(trigger, overlap, 'self')
    connect(player, overlap, 'Other')
    flow, _ = g.branch('dmg_overlap_branch', node_ref(overlap), flow, (8, 12))
    connect(node_ref(overlap), g.owned['dmg_overlap_branch'], 'Condition')

    distance = g.call('dmg_distance', 'Actor.GetDistanceTo', (8, 17), OtherActor=player)
    connect(player, distance, 'OtherActor')
    near = g.math('dmg_less_50', 'Less_DoubleDouble', (9, 16), A=node_ref(distance), B='90.0')
    flow, _ = g.branch('dmg_distance_branch', near, flow, (10, 12))
    connect(near, g.owned['dmg_distance_branch'], 'Condition')

    # GetPlayerPawn returns APawn; ApplyDamage belongs to BP_ThirdPersonCharacter_C.
    cast = g.discover('dmg_player_cast', 'CastToBP_ThirdPersonCharacter',
                      'CastToBP_ThirdPersonCharacter', (11, 14))
    must(cast.get_class().get_name() == 'K2Node_DynamicCast', '玩家类型转换节点类型不符')
    must('Object' in pins(cast, False), '玩家类型转换节点缺少 Object 引脚')
    connect(player, cast, 'Object')
    as_pin = next((n for n in pins(cast, True) if n.startswith('As')), None)
    cast_result = (cast, must(as_pin, '玩家类型转换节点缺少 As... 输出'))
    if 'execute' in pins(cast, False):
        connect(flow, cast, 'execute')
        flow = (cast, 'then')
    else:
        flow, _ = g.branch('dmg_cast_branch', g.valid('dmg_cast_valid', cast_result, (12, 15)), flow, (12, 12))

    apply = g.discover('dmg_apply', 'ApplyDamage', 'ApplyDamage', (13, 12),
                        prefer='BPThirdPersonCharacter')
    must('Damage' in pins(apply, False), f'ApplyDamage 缺少 Damage 引脚: {list(pins(apply, False))}')
    connect(cast_result, apply, 'self')
    damage = g.member('dmg_damage_get', 'Damage', '', None, (12, 18))
    connect(damage, apply, 'Damage')
    connect(flow, apply, 'execute')

    off = g.set_member('dmg_can_off', 'bCanDealDamage', '', None, 'false', (apply, 'then'), (14, 12))
    cooldown = g.member('dmg_cooldown_get', 'DamageCooldown', '', None, (14, 17))
    delay = g.call('dmg_delay', 'KismetSystemLibrary.Delay', (15, 12), Duration=cooldown)
    connect(off, delay, 'execute')
    connect(cooldown, delay, 'Duration')
    on = g.set_member('dmg_can_on', 'bCanDealDamage', '', None, 'true', (delay, 'then'), (16, 12))
    retry = g.local_call('dmg_retry', 'TryMonsterDamage', (17, 12))
    connect(on, retry, 'execute')

    # ---- DamageTrigger.OnComponentBeginOverlap -> TryMonsterDamage ----
    trigger_comp = must(_component(bp, _TRIGGER), f'找不到 {_TRIGGER} 组件模板')
    bound = g.bound_event('dmg_overlap_event', trigger_comp, (0, 26))
    must('OtherActor' in pins(bound, True),
         f'OnComponentBeginOverlap 缺少 OtherActor 引脚: {list(pins(bound, True))}')
    bound_player = node_ref(g.call('dmg_bound_player', 'GameplayStatics.GetPlayerPawn', (1, 28), PlayerIndex='0'))
    equals = g.math('dmg_bound_equal', 'EqualEqual_ObjectObject', (2, 27),
                    A=(bound, 'OtherActor'), B=bound_player)
    flow, _ = g.branch('dmg_bound_branch', equals, (bound, 'then'), (3, 26))
    connect(equals, g.owned['dmg_bound_branch'], 'Condition')
    connect((bound, 'OtherActor'), g.owned['dmg_bound_equal'], 'A')
    connect(bound_player, g.owned['dmg_bound_equal'], 'B')
    bound_call = g.local_call('dmg_bound_call', 'TryMonsterDamage', (4, 26))
    connect(flow, bound_call, 'execute')

    # ---- Stun entry also clears bIsChasing; the rest of the Stun chain is untouched ----
    stun = must(g.ed.find_event_node('Stun'), '找不到 Stun 自定义事件')
    off_chase = g.node('dmg_stun_chase_off', (-2, 11),
                       lambda: g.ed.add_set_member_variable_node('bIsChasing', ''))
    value(off_chase, 'bIsChasing', 'false')
    out = pin(stun, 'then', True)
    exec_in, then_out = pin(off_chase, 'execute'), pin(off_chase, 'then', True)
    peers = out.list_connected_pins()
    if peers and peers[0].get_owning_node().get_name() == off_chase.get_name():
        must(len(then_out.list_connected_pins()) == 1, 'Stun 链中 bIsChasing=false 的 then 已断线')
    else:
        must(len(peers) == 1, '原 Stun 事件 then 链已变化，未改写')
        old_target = peers[0]
        out.break_single_pin_link(old_target)
        must(out.try_create_connection(exec_in), '无法把 Stun 接到 bIsChasing=false')
        must(then_out.try_create_connection(old_target), '无法把 bIsChasing=false 接回原 Stun 链')
        edges.append(((stun, 'then'), off_chase, 'execute'))
    edges.append(((off_chase, 'then'), then_out.list_connected_pins()[0].get_owning_node(),
                  str(then_out.list_connected_pins()[0].get_pin_name())))
    verify_edges()
    must(g.ed.find_event_node('ReceiveTick') is None, '事件图中不应存在 ReceiveTick')


def build_monster_damage():
    """定义顺序：变量/组件/默认值 -> 编译保存 -> build_tasks() -> 伤害图 -> 编译保存 -> 复查。"""
    _must(not unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_game_world(), '请先退出 PIE')
    assets = _must(unreal.get_editor_subsystem(unreal.EditorAssetSubsystem), '缺少 EditorAssetSubsystem')
    bp = unreal.EditorAssetLibrary.load_asset(_MONSTER)
    _must(isinstance(bp, unreal.Blueprint), f'找不到 {_MONSTER}')
    _must(unreal.load_class(None, _MONSTER_C), f'无法加载 {_MONSTER_C}')

    # 1) 变量、SCS 组件、胶囊通道、蓝图变量默认值（编译期权威值），然后编译保存。
    _ensure_variables(bp)
    _ensure_trigger(bp)
    _ensure_capsule(bp)
    # NewVariables[].DefaultValue is set by add_member_variable(name, pin_type, text);
    # UBlueprint.NewVariables is not exposed to Python get_editor_property in 5.8.
    _compile_save(bp)
    if not _defaults_ok(bp):
        _repair_cdo(bp)
    _check_trigger(bp, _must(_component(bp, _TRIGGER), '编译后找不到 DamageTrigger'))
    _ensure_capsule(bp)

    # 2) 行为树任务引用 bIsChasing，必须在 BP_Monster 已具备该变量后运行。
    _tasks().build_tasks()

    # 3) 伤害图；蓝图可能已被其它编译重实例化，重新取资产。
    from editor_toolset.toolsets.programmatic import _TransactionScope
    bp = unreal.EditorAssetLibrary.load_asset(_MONSTER)
    _must(isinstance(bp, unreal.Blueprint), f'重新加载 {_MONSTER} 失败')
    with _TransactionScope('MonsterAI', 'Build monster touch-damage graph') as tx:
        _ensure_graph(bp, assets)
        _compile_save(bp)
        tx.commit()

    # 4) 最终复查；编译若重置了直接改的组件模板/CDO，在最后一次编译之后修复并保存（不再编译）。
    _ensure_trigger(bp)
    _ensure_capsule(bp)
    if not _defaults_ok(bp):
        _repair_cdo(bp)
    _ensure_trigger(bp)
    _ensure_capsule(bp)
    _must(unreal.EditorAssetLibrary.save_loaded_asset(bp, False), '最终复查后保存失败')
    _must(_defaults_ok(bp), '保存后 CDO 默认值不是 1.0/3.0/false/true')
    _check_trigger(bp, _must(_component(bp, _TRIGGER), '保存后找不到 DamageTrigger'))
    cap = _ensure_capsule(bp)
    entries = json.loads(_objects.get_properties(cap, ['bodyInstance']))['bodyInstance'][
        'collisionResponses']['responseArray']
    _must(_pawn_response(entries) is not None and _pawn_response(entries)['response'] == 'ECR_Block',
          '保存后胶囊对 Pawn 通道不是 Block')
    return 'BP_Monster 已添加伤害变量、DamageTrigger、伤害链与 3 秒冷却；已编译保存并复查。'
