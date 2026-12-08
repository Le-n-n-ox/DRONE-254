export function Subtitle({ text, visible }: { text: string; visible: boolean }) {
  return (
    <div id="sub" className={visible ? "visible" : "hidden"}>
      <b>DRONE:</b> {text}
    </div>
  );
}