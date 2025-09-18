import random
import re
from strenum import StrEnum
from nonebot.adapters import Bot, Event
from nonebot_plugin_session import EventSession
from nonebot_plugin_alconna import Match, UniMessage

from zhenxun.utils.enum import GoldHandle
from zhenxun.utils.message import MessageUtils
from zhenxun.models.user_console import UserConsole
from zhenxun.utils.withdraw_manage import WithdrawManager
from zhenxun.services.log import logger

from .. import global_arg
from ..models.db_model import OperatorCollect
from ..arknights_types import DrawHandleCtx, DrawResultType
from ..utils.storage import get_basic_painting_img
from ..matchers import draw_matcher, draw_info_matcher
from ..utils.utils import exec_db_write, create_transaction
from ..utils.operator import get_star_list, get_info_by_name
from ..utils.pic_make import simulate_image, generate_character_grid_pic


class PreNot(StrEnum):
    """前置不通过的理由"""

    NoEnoughGold = "NoEnoughGold"
    """没有足够金币"""
    NoData = "NoData"
    """没有数据"""


@draw_matcher.handle()
async def _(
    bot: Bot, session: EventSession, event: Event, num: Match[str], is_new: Match[bool]
):
    transaction = create_transaction()
    ctx = DrawHandleCtx(session=session, transaction=transaction)

    is_new_draw = is_new.result

    num_str = num.result.strip()
    num_str = re.sub(r"连$", "", num_str)
    draw_count = str_to_num(num_str) if num_str else 1

    # logger.info(f"抽卡指令触发：是否为新干员加权 = {is_new_draw}, 抽卡次数 = {draw_count}")

    if not ctx.get_user_id():
        await MessageUtils.build_message("用户id为空...").finish()

    list_prenot = []
    if not await before_draw(ctx, draw_count, list_prenot):
        await MessageUtils.build_message(",".join(list_prenot)).finish()

    draw_result = await draw(ctx, draw_count, is_new_draw)
    msg = await draw_result_to_msg(ctx, draw_result)
    receipt = await msg.send(reply_to=True)
    if receipt:
        await after_draw(ctx, draw_count)
        if need_withdraw(draw_result):
            message_id = receipt.msg_ids[0]["message_id"]
            await WithdrawManager.withdraw_message(
                bot,
                message_id,
                global_arg.plugin_config.get("WITHDRAW_DRAW_DRAW_PIC"),
                session,
            )


async def draw_result_to_msg(
    ctx: DrawHandleCtx, draw_result: list[DrawResultType]
) -> UniMessage:
    """处理结果，转为消息，增加黄票和保底信息"""
    msg_list = []
    ticket_add = 0
    six_star_notes = []

    # 单抽情况
    if len(draw_result) == 1:
        name, drawed_count, pity = draw_result[0]
        info = get_info_by_name(name)
        star_text = "★" * info.star
        img = await get_basic_painting_img(name, 1)
        ticket_add = cal_ticket(info.star, drawed_count)
        text = f"本次抽到了{name}，星级为{star_text}，第{drawed_count}次抽到，获得{ticket_add}黄票"
        if pity is not None:
            text += f"\n在第 {pity} 抽时出货！"
        msg_list.extend((img, text))
        final_pity = await OperatorCollect.get_six_guarantee_count(
            str(ctx.get_user_id())
        )
        msg_list.append(f"当前已累计{final_pity}抽未出六星。")

    # 十连及倍数情况
    elif len(draw_result) > 1:
        # 1. 优先生成并添加所有图片
        group_size = 10
        groups = [
            draw_result[i : i + group_size]
            for i in range(0, len(draw_result), group_size)
        ]
        for group in groups:
            img = await simulate_image(group)
            msg_list.append(img)

        # 2. 遍历所有结果，计算黄票和六星信息
        for item in draw_result:
            name, drawed_count, pity = item
            info = get_info_by_name(name)
            ticket_add += cal_ticket(info.star, drawed_count)
            if pity is not None:  # 是六星
                six_star_notes.append(f"在第{pity}抽时抽出了{name}")

        # 3. 获取最终的保底计数
        final_pity = await OperatorCollect.get_six_guarantee_count(
            str(ctx.get_user_id())
        )

        # 4. 组装最终的总结文本
        summary_parts = [f"累计获得{ticket_add}黄票"]
        if six_star_notes:
            summary_parts.append("，".join(six_star_notes))
        summary_parts.append(f"当前已累计{final_pity}抽未出六星。")

        summary_text = "，".join(summary_parts)
        msg_list.append(summary_text)

    # 写入数据库
    if ticket_add > 0:
        await exec_db_write(
            ctx.transaction,
            lambda: OperatorCollect.add_ticket(str(ctx.get_user_id()), ticket_add),
        )
    return MessageUtils.build_message(msg_list)


async def draw(
    ctx: DrawHandleCtx, draw_count: int, is_new_draw: bool
) -> list[DrawResultType]:
    """抽卡函数"""
    list_result: list[DrawResultType] = []
    for _ in range(draw_count):
        result = await draw_single(ctx, is_new_draw)
        list_result.append(result)
    return list_result


async def draw_single(ctx: DrawHandleCtx, is_new_draw: bool) -> DrawResultType:
    ranges = [
        (0, 0.02, 6),  # 第一组参数
        (0.92, 1, 5),  # 第二组参数
        (0.42, 0.92, 4),  # 第三组参数
        (0.02, 0.42, 3),  # 第四组参数
    ]

    result = await try_draw_assist(ctx, ranges, is_new_draw)
    return result or ("", 0, None)


async def try_draw_assist(
    ctx: DrawHandleCtx, ranges: list[tuple], is_new_draw: bool
) -> DrawResultType | None:
    """接受一组参数来调用抽取辅助函数"""
    rand = random.random()
    for rand_l, rand_r, star_value in ranges:
        result = await draw_assist(ctx, rand, rand_l, rand_r, star_value, is_new_draw)
        if isinstance(result, tuple):
            return result
    return None  # 如果没有命中任何情况


async def draw_assist(
    ctx: DrawHandleCtx,
    rand_value: float,
    rand_l: float,
    rand_r: float,
    star_value: int,
    is_new_draw: bool,
) -> DrawResultType | None:
    """抽取辅助函数, 根据rand rand_l rand_r 来根据概率命中"""
    six_record = await OperatorCollect.get_six_guarantee_count(str(ctx.get_user_id()))
    if star_value == 6:
        over_fifty = six_record - 50
        if over_fifty > 0:
            rand_r += over_fifty * 0.02
    if rand_value < rand_l or rand_value >= rand_r:
        return None

    new_operators_for_star = global_arg.new_operators_by_rarity.get(star_value, [])
    result_name = ""

    if is_new_draw and new_operators_for_star and random.random() < 0.5:
        result_name = random.choice(new_operators_for_star)
    else:
        all_operators_for_star = get_star_list(star_value)
        if is_new_draw and new_operators_for_star:
            regular_operators = [
                op for op in all_operators_for_star if op not in new_operators_for_star
            ]
            if not regular_operators:
                regular_operators = all_operators_for_star
            result_name = random.choice(regular_operators)
        else:
            result_name = random.choice(all_operators_for_star)

    await exec_db_write(
        ctx.transaction,
        lambda: OperatorCollect.operator_record(str(ctx.get_user_id()), result_name),
    )
    info = get_info_by_name(result_name)
    pity_for_return = None
    if info.star == 6:
        pity_for_return = six_record + 1  # Current pity count
        await exec_db_write(
            ctx.transaction,
            lambda: OperatorCollect.record_six_draw(
                str(ctx.get_user_id()), result_name
            ),
            lambda: OperatorCollect.record_clear(str(ctx.get_user_id())),
        )
    drawed_count = await OperatorCollect.get_operator_num(
        str(ctx.get_user_id()),
        result_name,
    )
    return (result_name, drawed_count, pity_for_return)


async def before_draw(ctx: DrawHandleCtx, draw_count: int, list_prenot: list) -> bool:
    return await judge_gold(ctx, draw_count, list_prenot)


async def after_draw(ctx: DrawHandleCtx, draw_count: int):
    await reduce_gold(ctx, draw_count * global_arg.plugin_config.get("PRICE"))


async def reduce_gold(ctx: DrawHandleCtx, gold: int):
    await exec_db_write(
        ctx.transaction,
        lambda: UserConsole.reduce_gold(
            str(ctx.get_user_id()),
            gold,
            GoldHandle.PLUGIN,
            "zhenxun_plugin_arknights_collect_operator",
        ),
    )


async def judge_gold(ctx: DrawHandleCtx, draw_count: int, list_prenot: list) -> bool:
    gold_now = (await UserConsole.get_user(str(ctx.get_user_id()))).gold
    result = gold_now >= draw_count * global_arg.plugin_config.get("PRICE")
    if not result:
        list_prenot.append(PreNot.NoEnoughGold)
    return result


def cal_ticket(star: int, drawed_count: int) -> int:
    """根据抽到的次数计算获得的黄票"""
    if drawed_count == 1:
        return 1
    ticket_dict: dict[int, tuple[int, int]] = {
        6: (10, 25),
        5: (5, 13),
        4: (0, 1),
        3: (0, 0),
    }
    return ticket_dict[star][0] if drawed_count <= 5 else ticket_dict[star][1]


def need_withdraw(results: list[DrawResultType]) -> bool:
    """判断是否需要撤回,3个以上五星,或是6星"""
    five_count = 0
    for _ in results:
        info = get_info_by_name(_[0])
        if info.star == 6:
            return False
        if info.star == 5:
            five_count += 1
    return five_count < 3


@draw_info_matcher.handle()
async def _(session: EventSession, info_type: Match[str]):
    _type = info_type.result if info_type.available else "干员"
    user_id = str(session.id1)
    data_list = (
        (await OperatorCollect.get_six_record(user_id))
        if _type == "六星记录"
        else await OperatorCollect.get_all_operators_num(user_id)
    )
    if data_list:
        data_list.reverse()
        img = await generate_character_grid_pic(data_list)
        msg_list = [img, _type]
        await MessageUtils.build_message(msg_list).finish(reply_to=True)


def str_to_num(_str: str) -> int:
    if not _str:
        return 1
    if _str.isdigit():
        return int(_str)
    chinese_num_map = {
        "一": 1,
        "二": 2,
        "三": 3,
        "四": 4,
        "五": 5,
        "六": 6,
        "七": 7,
        "八": 8,
        "九": 9,
        "十": 10,
        "百": 100,
    }
    num = 0
    temp = 0
    unit = 1
    for char in reversed(_str):
        if char in chinese_num_map:
            val = chinese_num_map[char]
            if val >= 10:
                if val > unit:
                    unit = val
                else:
                    unit *= val
            else:
                num += val * unit
        else:
            return 1  # Not a valid chinese number string
    if temp > 0:
        num += temp
    return num if num > 0 else 1
