from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton

def settings_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Upload Type", callback_data="set:upload_type")],
        [InlineKeyboardButton("Caption", callback_data="set:caption")],
        [InlineKeyboardButton("Thumbnail", callback_data="set:thumbnail")],
        [InlineKeyboardButton("Filename Prefix", callback_data="set:prefix")],
        [InlineKeyboardButton("Filename Suffix", callback_data="set:suffix")],
        [InlineKeyboardButton("Replace Filename", callback_data="set:fname_rep")],
        [InlineKeyboardButton("Replace Caption", callback_data="set:cap_rep")],
    ])

def upload_type_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Document", callback_data="set:ut:document"),
         InlineKeyboardButton("Media", callback_data="set:ut:media")],
    ])

def back_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("« Back", callback_data="set:back")]
    ])