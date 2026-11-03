import traceback
import sys
sys.path.append('.')
from ui.math_renderer import split_message_with_math, render_latex_to_image, _check_matplotlib

print('Matplotlib active:', _check_matplotlib())

test_str = 'Here is math: $E=mc^2$ and block $$\\frac{a}{b}$$'
segments = split_message_with_math(test_str)
print('Segments:', segments)

if len(segments) > 1:
    try:
        img = render_latex_to_image(segments[1]['content'])
        print('Image created:', img is not None)
        if not img:
            print('Image creation failed inside render_latex_to_image.')
    except Exception as e:
        print("EXCEPTION:")
        traceback.print_exc()
