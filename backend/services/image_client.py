import os 
import binascii
import sys
import base64
from typing import Optional, List, Dict
import requests
import time
import json
from backend.config import *
from backend.services import api_errors


# 拟人景物表情护栏。注意：扩散模型对"禁止/不要"这类否定句几乎免疫，
# 而且提示词里出现的名词本身就会变成画面内容——早先这里写着"只有小熊等动物角色
# 可以有小脸"，结果画小孩的书里凭空多出一只小熊。所以只做正向描述，不点动物。
FACE_GUARD = (
    "景物只画形状、不画表情：月亮是一轮干净的弯月，太阳是暖色圆盘，"
    "云朵是纯白的棉花团，星星是小黄点，山和树只画轮廓与色块。"
    "画面里只出现故事情节写到的角色，角色的五官用简笔画处理。"
)
# 人物比例护栏：模型拿到一张只剩头肩的小裁片做底，会把头放大到占满画布。
# 这一句是正向约束，必须和"用整页原图当底"配合才稳。
BODY_GUARD = (
    "人物按正常儿童比例来画：头身比约 1:4，画全身或大半身，头不能放大；"
    "五官简洁童趣（圆点眼睛、小弧线嘴巴），不画长睫毛、雀斑、写实高光或成人化妆容；"
    "道具与服装的颜色沿用本页原图的配色，不要换色（原图是红气球就画红气球）。"
)
# 扩散模型（Kolors 等）的负向提示词：与 FACE_GUARD 配合，双保险
FACE_NEGATIVE = (
    "realistic eyeball, pupil, teeth, creepy face, uncanny, "
    "moon with human face, photorealistic eyes, 恐怖, 诡异, 写实眼球, 牙齿, "
    # 大头娃娃 / 比例失调：小裁片放大的典型后果
    "oversized head, giant head, bobblehead, chibi proportions, "
    "disproportionate body, tiny body, 大头娃娃, 头大身子小, 比例失调, 头身比失调, "
    "long eyelashes, freckles, realistic face, adult makeup, "
    "长睫毛, 雀斑, 写实五官, 成人妆容, "
    "text, letters, words, watermark, caption box, 文字, 字幕, 文字框, "
    "pseudo text, gibberish characters, fake letters, calligraphy strokes, "
    "乱码, 假字, 伪文字, 印章, 题字, "
    # 分栏/黑边/黑块：贴图或参考图边缘有暗部时，模型会照着画成一条黑带
    "black band, black bar, black block, letterbox, split frame, border, frame, "
    "黑边, 黑条, 黑块, 分栏, 画框"
)



def decode_base64_to_image(base64_str: str, output_path: str) -> bool:
    """解码 base64 字符串为图片"""
    try:
        # 补全填充字符
        padding = len(base64_str) % 4
        if padding != 0:
            base64_str += "=" * (4 - padding)
        
        # 解码并保存
        image_data = base64.b64decode(base64_str)
        with open(output_path, "wb") as f:
            f.write(image_data)
        return True
    except binascii.Error as e:
        print(f"Base64 解码失败: {e}")
        return False
    except Exception as e:
        print(f"其他错误: {e}")
        return False
    
class OpenAIImageGenerator:
    """图片生成器 - 使用 gemini-3-pro-image 生成吉卜力风格图片"""
    def __init__(self, base_url, api_key, model):
        self.url = base_url 
        self.headers = {
            "Authorization": f"Bearer {api_key}",  
            "Content-Type": "application/json"
        }
        self.model = model
        
    def call(self, params):
        story_text = params.get("story_text", "这是一片蓝蓝的天空")
        story_title = params.get("story_title", "儿童故事")
        main_role = params.get("main_role", "可爱的小动物")
        scene = params.get("scene", "美丽的大自然")
        prev_image_base64 = params.get("prev_image_base64", None)
        paragraph_index = params.get("paragraph_index", 0)
        session_dir = params.get("session_dir", None)
        # 风格约束：由角色资产卡生成（保持与原绘本画风一致）
        style_prompt = params.get("style_prompt", "温馨可爱的吉卜力画风")
        role_hint = params.get("role_hint", "")

        prompt = f"""现在告诉你故事背景和当前章节的内容，请你生成一张符合当前章节内容的图画。

以下是故事情节：
    "story_title": "{story_title}",
    "main_role": "{main_role}",
    "scene": "{scene}",
    "chapter_content": "{story_text}"

画风要求：
1. {style_prompt}
2. 画面要充满童趣，色彩明亮柔和
3. {FACE_GUARD}
4. {BODY_GUARD}
5. 同一本绘本里各页画的是同一个主角（发型、服装、体型前后一致）
6. 背景要精致细腻，有氛围感
{f"角色外观约束：{role_hint}" if role_hint else ""}
{f"7. 注意保持人物面容、服装与故事风格与上一张图像的一致性" if prev_image_base64 else ""}

最后再强调一遍：{FACE_GUARD}
"""
        
        # 构建消息内容
        message_content = [{"type": "text", "text": prompt}]
        
        # 如果有上一张图片，添加到消息中以保持一致性
        if prev_image_base64:
            message_content.append({
                "type": "image_url",
                "image_url": {
                    "url": f"data:image/jpeg;base64,{prev_image_base64}"
                }
            })
        
        payload = json.dumps({
            "model": self.model,
            "messages": [
                {"role": "user", "content": message_content}
            ],
            "modalities": ["text", "image"],
            "extra_body": {
                "generationConfig": {
                    "imageConfig": {
                        "imageSize": "1K"
                    }
                }
            }
        })
        
        try:
            max_retries = 6
            for retry in range(max_retries):
                response = requests.request("POST", self.url, headers=self.headers, data=payload, timeout=3000)
                print(f"图片生成 API 状态码: {response.status_code} (尝试 {retry + 1}/{max_retries})")
                
                response_json = response.json()
                
                # 检查响应中是否有错误
                if 'error' in response_json:
                    error_msg = response_json['error']
                    raise Exception(f"API 错误: {error_msg}")
                
                # 检查是否有 choices 字段：上游账号级错误（余额/鉴权/限流）不会有 choices，
                # 这种情况重试也没用，直接带着人话报错抛出。
                if 'choices' not in response_json:
                    upstream = api_errors.report(response_json, tag="image")
                    if upstream:
                        raise Exception(upstream)
                    raise Exception(f"API 响应格式错误，缺少 'choices' 字段: {api_errors.dump(response_json)}")
                
                # 提取图片内容
                message = response_json['choices'][0]['message']
                img_res_list = message.get('images', [])
                
                # 如果没有图片，重试
                if not img_res_list and retry < max_retries - 1:
                    print(f"   未获取到图片，重试中...")
                    continue
                
                image_paths = []
                for idx, img in enumerate(img_res_list):
                    image_url = img.get('image_url', {}).get('url', '')
                    if ',' in image_url:
                        base64_str = image_url.split(",")[1]
                        timestamp = int(time.time())
                        filename = f"image_{paragraph_index}_{idx}.png"
                        
                        # 如果有session_dir，保存到对应目录
                        if session_dir:
                            output_path = os.path.join(session_dir, "images", filename)
                        else:
                            output_path = f"{TARGET_DIR}/output_image_{timestamp}_{paragraph_index}_{idx}.png"
                        
                        success = decode_base64_to_image(base64_str, output_path)
                        if success:
                            print(f"图片已保存: {output_path}")
                            image_paths.append(output_path)
                
                if image_paths:
                    return {
                        'success': True,
                        'image_paths': image_paths,
                        'message': message
                    }
            
            # 所有重试都失败
            return {
                'success': False,
                'image_paths': [],
                'message': None
            }
            
        except Exception as e:
            print(f"图片生成错误: {str(e)}")
            raise


class SiliconFlowImageGenerator:
    """硅基流动文生图/图生图适配（Kolors / Qwen-Image 等）。

    协议：POST {base}/v1/images/generations，返回 images[].url（1 小时有效，需立刻下载）。
    支持传入底图做图生图（保持与原绘本画风一致），输出与 OpenAIImageGenerator 相同结构。
    """

    def __init__(self, base_url, api_key, model="Kwai-Kolors/Kolors",
                 edit_model: str = ""):
        self.url = base_url.rstrip("/")
        if "/images/generations" not in self.url:
            # 兼容两种端点写法：带 /v1 前缀的 base 或完整接口地址
            if self.url.endswith("/v1"):
                self.url += "/images/generations"
            else:
                self.url += "/v1/images/generations"
        self.headers = {"Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json"}
        self.model = model
        # 带参考图时必须切到编辑模型：文生图模型（Kolors）不认识 image 字段，
        # 会把"照着参考图画"悄悄变成"凭空画"，人物长相和场景全凭提示词。
        self.edit_model = edit_model or model

    def call(self, params):
        story_text = params.get("story_text", "")
        story_title = params.get("story_title", "儿童绘本")
        main_role = params.get("main_role", "")
        scene = params.get("scene", "")
        prev_image_b64 = params.get("prev_image_base64")
        session_dir = params.get("session_dir")
        style_prompt = params.get("style_prompt", "温馨可爱的吉卜力画风")
        role_hint = params.get("role_hint", "")
        palette_hint = params.get("palette_hint", "")
        strength = float(params.get("strength") or 0.65)
        raw_prompt = params.get("raw_prompt", "")

        # raw_prompt：调用方自带完整提示词（纯文生图重绘用）。
        # 为什么需要它：模板里 FACE_GUARD / BODY_GUARD 列举了"太阳/云朵/星星/
        # 月亮/山/树"这些名词，图生图有底图压着不显；纯文生图时这些名词本身
        # 会被画出来（要求画室内搭积木，结果出来晴天草地+太阳+星星+气球）。
        # 重绘模式改由 imagegen 按"场景+人物+动作"直接写，不拼通用模板。
        prompt = raw_prompt.strip() if raw_prompt else (
                  f"儿童绘本插画，{style_prompt}，色彩明亮柔和，充满童趣。{FACE_GUARD}"
                  f"整幅画面铺满，不要分栏、不要边框、不要黑边或黑块。"
                  f"{BODY_GUARD}"
                  f"同一本绘本里各页画的是同一个主角，发型、服装、体型、配色前后一致。"
                  f"场景：{scene or story_title}。{f'角色外观：{role_hint}。' if role_hint else ''}"
                  f"{f'本页配色（沿用原图）：{palette_hint}。' if palette_hint else ''}"
                  f"情节：{story_text}。相邻的角色和道具要有接触关系"
                  f"（手持、牵着、坐在上面都要画出来，不要悬空断开）。"
                  f"画面中不要出现任何文字、字幕、印章或文字框；"
                  # 初始化图上若还有版面痕迹，模型爱画"看着像字但读不出来的假字"
                  f"也不要画任何像字的笔画、乱码或装饰性假字，留白处就画成干净的底色或图案。"
                  f"再次强调：{BODY_GUARD}{FACE_GUARD}")

        # 参考图编辑（Qwen-Image-Edit 系列）：image 是"要照着改的参考图"，
        # 不是图生图的初始化噪声图，因此不接受 strength；steps/guidance 也不吃。
        edit_b64 = params.get("edit_image_b64")

        payload = {"model": (self.edit_model if edit_b64 else self.model), "prompt": prompt,
                   "image_size": params.get("image_size", "1024x1024"),
                   "batch_size": 1,
                   "negative_prompt": params.get("negative_prompt") or FACE_NEGATIVE}
        if edit_b64:
            payload["image"] = f"data:image/png;base64,{edit_b64}"
        else:
            payload["num_inference_steps"] = 25
            payload["guidance_scale"] = 7.5
        if params.get("seed") is not None:
            payload["seed"] = int(params["seed"])
        if prev_image_b64 and not edit_b64:
            # 图生图：以原页整图（或上一页关键帧）为底，约束画风、角色与配色一致性。
            # 底图越接近"整页"，比例和配色就越不会被改坏；strength 由调用方按底图类型给。
            payload["image"] = f"data:image/png;base64,{prev_image_b64}"
            payload["strength"] = strength

        try:
            resp = requests.post(self.url, headers=self.headers,
                                 json=payload, timeout=120)
            if resp.status_code != 200:
                try:
                    body = resp.json()
                except Exception:
                    body = {"message": resp.text[:200]}
                hint = api_errors.report(body, tag="image") or api_errors.dump(body, 200)
                print(f"图片生成失败 HTTP {resp.status_code}: {hint}")
                return {"success": False, "image_paths": [], "message": hint}
            data = resp.json()
            out_dir = None
            if session_dir:
                out_dir = os.path.join(session_dir, "images")
                os.makedirs(out_dir, exist_ok=True)
            paths = []
            for idx, img in enumerate(data.get("images", [])):
                url = img.get("url")
                if not url:
                    continue
                filename = f"image_{params.get('paragraph_index', 0)}_{idx}.png"
                output_path = (os.path.join(out_dir, filename) if out_dir
                               else f"output_image_{int(time.time())}_{idx}.png")
                if self._download(url, output_path):
                    paths.append(output_path)
            return {"success": bool(paths), "image_paths": paths, "message": data}
        except Exception as e:
            print(f"图片生成错误: {e}")
            raise

    @staticmethod
    def _download(url, output_path):
        try:
            r = requests.get(url, timeout=60)
            r.raise_for_status()
            with open(output_path, "wb") as f:
                f.write(r.content)
            return True
        except Exception as e:
            print(f"图片下载失败: {e}")
            return False


def create_image_generator(base_url, api_key, model, edit_model: str = ""):
    """按端点自动选择协议：硅基流动专用协议 / 参考 OpenAI chat 协议。"""
    if not base_url:
        return None
    if "siliconflow" in base_url.lower():
        return SiliconFlowImageGenerator(base_url, api_key, model, edit_model)
    return OpenAIImageGenerator(base_url, api_key, model)
