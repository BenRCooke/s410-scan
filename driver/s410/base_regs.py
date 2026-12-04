"""Power-on register state for the S410 Plus (USB 07b3:182b).

115 (register, value) pairs observed on the device after the Windows driver initialises
it. Writing them enables the paper sensor; none of them starts the motor or lamp.
"""

BASE_REGS = bytes.fromhex(
    "01a0027803100402054806d80700084009000a480b6a0c001100120013481430"
    "16301700180019051a801b001c001d001e101f00200121002206250026002700"
    "280029402a002b002c042db03000312032a23386348135ff36ff376438743900"
    "3a003b003c003d003e003f01520153045407550a560d57105f007d007e557ff0"
    "8000813c8200830084148500862787ec8800894f8a008b008c008d008e008f00"
    "9000910092009300940095009600970098009a3f9b3f9c7f9f00a009a131a200"
    "a3d0a400a504a600a750a800a950aa00ab04ac00ad2fae00af04b000b101b800"
    "b900bd00be00"
)

assert len(BASE_REGS) == 230


def pairs() -> list[tuple[int, int]]:
    return [(BASE_REGS[i], BASE_REGS[i + 1]) for i in range(0, len(BASE_REGS), 2)]
